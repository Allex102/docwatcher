"""One session advisory lock per version. No transaction spans model or Qdrant I/O."""

import json
import logging
from datetime import timedelta
from time import monotonic
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from docwatcher.documents.enums import VersionStatus
from docwatcher.indexing.embeddings import Embeddings, ModelMismatch
from docwatcher.indexing.repository import VectorJobRepository, lock_key
from docwatcher.infrastructure.qdrant import Qdrant
from docwatcher.infrastructure.tei import TEI
from docwatcher.models import Document, DocumentChunk, DocumentVersion, VectorCollection, VectorJob
from docwatcher.observability import metrics

logger = logging.getLogger(__name__)


class Superseded(Exception):
    """The worker lost the PostgreSQL connection or its task was replaced."""


async def _start(
    conn: AsyncConnection, version_id: UUID, collection: str, bucket: str
) -> VectorJob | None:
    async with AsyncSession(conn, expire_on_commit=False) as session, session.begin():
        job = await session.scalar(
            select(VectorJob).where(
                VectorJob.version_id == version_id,
                VectorJob.collection == collection,
                VectorJob.bucket == bucket,
                VectorJob.available_at <= func.now(),
            )
        )
        if not job or job.cleanup:
            return job
        doc = await session.get(Document, job.document_id, with_for_update=True)
        version = await session.get(DocumentVersion, version_id, with_for_update=True)
        if not doc or doc.deleting or not version or version.tenant_id != job.tenant_id:
            return None
        current = await session.scalar(
            select(VectorJob.run_id).where(
                VectorJob.version_id == version_id,
                VectorJob.collection == collection,
                VectorJob.available_at.is_not(None),
            )
        )
        if current != job.run_id or version.status not in (
            VersionStatus.CHUNKED,
            VersionStatus.EMBEDDING,
        ):
            return None
        # A retry must fence an earlier worker even when the version hasn't changed.
        job.run_id = uuid4()
        version.status = VersionStatus.EMBEDDING
        version.error_code = None
        return job


async def _check(conn: AsyncConnection, job: VectorJob) -> None:
    if conn.invalidated or conn.closed:
        raise Superseded
    async with AsyncSession(conn) as session:
        current = await session.get(VectorJob, (job.version_id, job.collection))
        if not current or current.run_id != job.run_id or current.available_at is None:
            raise Superseded


async def _write(conn: AsyncConnection, job: VectorJob, embed: Embeddings, store: Qdrant) -> None:
    if job.cleanup:
        await store.cleanup(job)
        return
    if job.model != embed.provider.version:
        raise ModelMismatch("Job requires a different model")
    if isinstance(embed.provider, TEI):
        await embed.provider.verify()
    await _check(conn, job)
    async with conn.begin():
        await conn.execute(
            insert(VectorCollection)
            .values(collection=job.collection, model=job.model)
            .on_conflict_do_nothing()
        )
        model = await conn.scalar(
            select(VectorCollection.model).where(VectorCollection.collection == job.collection)
        )
        if model != job.model:
            raise ModelMismatch("Select a new collection for this revision")
    await store.ensure()
    offset = 0
    while True:
        await _check(conn, job)
        async with AsyncSession(conn) as session:
            version = await session.get(DocumentVersion, job.version_id)
            if not version:
                raise Superseded
            if offset == version.chunk_count:
                break
            chunks = list(
                await session.scalars(
                    select(DocumentChunk)
                    .where(
                        DocumentChunk.tenant_id == job.tenant_id,
                        DocumentChunk.document_id == job.document_id,
                        DocumentChunk.version == version.version,
                        DocumentChunk.chunk_index >= offset,
                    )
                    .order_by(DocumentChunk.chunk_index)
                    .limit(embed.batch_size)
                )
            )
            if not chunks or chunks[-1].chunk_index != offset + len(chunks) - 1:
                raise ValueError("Missing chunk")
        vectors = await embed.encode([c.content for c in chunks])
        await _check(conn, job)
        await store.upsert(job, chunks, vectors, job.model)
        offset += len(chunks)
    await _check(conn, job)
    await store.cleanup(job)
    await _check(conn, job)


async def _finish(conn: AsyncConnection, job: VectorJob, error: str | None) -> None:
    if conn.invalidated:
        raise Superseded
    async with AsyncSession(conn) as session, session.begin():
        current = await session.get(
            VectorJob, (job.version_id, job.collection), with_for_update=True
        )
        if not current or current.run_id != job.run_id or current.available_at is None:
            raise Superseded
        if not error and job.cleanup:
            await session.delete(current)
            return
        version = (
            None
            if job.cleanup
            else await session.get(DocumentVersion, job.version_id, with_for_update=True)
        )
        if error and (job.cleanup or error == "indexing_unavailable"):
            current.attempt += 1
            current.available_at = func.now() + timedelta(
                seconds=min(300, 2 ** min(9, current.attempt))
            )
            if version:
                version.status = VersionStatus.CHUNKED
                version.error_code = error
            return
        current.available_at = None
        if version:
            version.status = VersionStatus.FAILED if error else VersionStatus.INDEXED
            version.error_code = error
            if not error:
                await VectorJobRepository(session).retire(job.version_id, keep=job.collection)


def failure_code(exc: Exception) -> str:
    if isinstance(exc, ModelMismatch):
        return "indexing_configuration"
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in {401, 403}:
            return "indexing_configuration"
        if status in {408, 429} or status >= 500:
            return "indexing_unavailable"
    elif isinstance(exc, httpx.TransportError):
        return "indexing_unavailable"
    return "indexing_failed"


async def _execute(conn: AsyncConnection, job: VectorJob, embed: Embeddings, store: Qdrant) -> None:
    started = monotonic()
    hits, misses = embed.hits, embed.misses
    result = "interrupted"
    try:
        error = None
        try:
            await _write(conn, job, embed, store)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            error = failure_code(exc)
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            logger.error(
                json.dumps(
                    {
                        "event": "index_error",
                        "version_id": str(job.version_id),
                        "error": error,
                        "type": type(exc).__name__,
                        "status": status,
                    }
                )
            )
        await _finish(conn, job, error)
        result = error or ("deleted" if job.cleanup else "indexed")
    except Superseded:
        result = "superseded"
        if not job.cleanup:
            # Remove only this generation. The periodic sweep also covers a crash
            # or a delayed response that arrives after this compensating request.
            try:
                await store.cleanup(job, only_run=True)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                logger.warning(json.dumps({"event": "cleanup_deferred", "run_id": str(job.run_id)}))
    finally:
        metrics.jobs.labels("indexing", result).observe(monotonic() - started)
        logger.info(
            json.dumps(
                {
                    "event": "vector_job",
                    "version_id": str(job.version_id),
                    "run_id": str(job.run_id),
                    "collection": job.collection,
                    "result": result,
                    "attempt": job.attempt + 1,
                    "duration_ms": round((monotonic() - started) * 1000),
                    "cache_hits": embed.hits - hits,
                    "cache_misses": embed.misses - misses,
                }
            )
        )


async def run_once(engine: AsyncEngine, bucket: str, embed: Embeddings, store: Qdrant) -> bool:
    async with engine.connect() as conn:
        async with conn.begin():
            ids = (
                await conn.execute(
                    select(VectorJob.version_id, VectorJob.collection)
                    .where(
                        VectorJob.bucket == bucket,
                        VectorJob.available_at <= func.now(),
                        or_(VectorJob.cleanup.is_(True), VectorJob.collection == store.collection),
                    )
                    .order_by(VectorJob.available_at)
                    .limit(32)
                )
            ).all()
        for version_id, collection in ids:
            key = lock_key(version_id)
            async with conn.begin():
                locked = await conn.scalar(select(func.pg_try_advisory_lock(key)))
            if not locked:
                continue
            try:
                job = await _start(conn, version_id, collection, bucket)
                if job is None:
                    continue
                await _execute(conn, job, embed, store.target(collection))
                return True
            finally:
                if not conn.invalidated and not conn.closed:
                    async with conn.begin():
                        await conn.execute(select(func.pg_advisory_unlock(key)))
    return False
