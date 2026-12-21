"""One session advisory lock per version. No transaction spans model or Qdrant I/O."""

import logging
from datetime import timedelta
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from docwatcher.documents.enums import VersionStatus
from docwatcher.models import Document, DocumentChunk, DocumentVersion, VectorJob

from .embeddings import Embeddings
from .qdrant import Qdrant

logger = logging.getLogger(__name__)


async def _start(conn: AsyncConnection, version_id: UUID, bucket: str) -> VectorJob | None:
    async with AsyncSession(conn, expire_on_commit=False) as session, session.begin():
        job = await session.scalar(
            select(VectorJob).where(
                VectorJob.version_id == version_id,
                VectorJob.bucket == bucket,
                VectorJob.available_at <= func.now(),
            )
        )
        if not job or job.cleanup:
            return job
        # Same lock order as reindex, reprocess and DELETE.
        doc = await session.get(Document, job.document_id, with_for_update=True)
        version = await session.get(DocumentVersion, version_id, with_for_update=True)
        if not doc or doc.deleting or not version or version.tenant_id != job.tenant_id:
            return None
        if (
            await session.scalar(select(VectorJob.run_id).where(VectorJob.version_id == version_id))
            != job.run_id
        ):
            return None
        if version.status not in (VersionStatus.CHUNKED, VersionStatus.EMBEDDING):
            return None
        version.status = VersionStatus.EMBEDDING
        version.error_code = None
        return job


async def _write(conn: AsyncConnection, job: VectorJob, embed: Embeddings, store: Qdrant) -> None:
    if job.cleanup:
        await store.cleanup(job)
        return
    await store.ensure()
    offset = 0
    while True:
        async with AsyncSession(conn) as session:
            current = await session.get(VectorJob, job.version_id)
            if not current or current.run_id != job.run_id:
                return
            version = await session.get(DocumentVersion, job.version_id)
            if not version:
                return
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
        await store.upsert(job, chunks, vectors, embed.provider.version)
        offset += len(chunks)
    await store.cleanup(job)


async def _finish(conn: AsyncConnection, job: VectorJob, *, success: bool, permanent: bool) -> None:
    async with AsyncSession(conn) as session, session.begin():
        current = await session.get(VectorJob, job.version_id, with_for_update=True)
        if not current or current.run_id != job.run_id:
            return
        version = (
            None
            if job.cleanup
            else await session.get(DocumentVersion, job.version_id, with_for_update=True)
        )
        if success or (permanent and not job.cleanup):
            if version:
                version.status = VersionStatus.INDEXED if success else VersionStatus.FAILED
                version.error_code = None if success else "indexing_failed"
            await session.delete(current)
        else:
            current.attempt += 1
            current.available_at = func.now() + timedelta(
                seconds=min(300, 2 ** min(9, current.attempt))
            )
            if version:
                version.status = VersionStatus.CHUNKED
                version.error_code = "indexing_unavailable"


async def run_once(engine: AsyncEngine, bucket: str, embed: Embeddings, store: Qdrant) -> bool:
    async with engine.connect() as conn:
        async with conn.begin():
            ids = list(
                await conn.scalars(
                    select(VectorJob.version_id)
                    .where(VectorJob.bucket == bucket, VectorJob.available_at <= func.now())
                    .order_by(VectorJob.available_at)
                    .limit(32)
                )
            )
        for version_id in ids:
            key = int.from_bytes(version_id.bytes[:8], signed=True)
            async with conn.begin():
                locked = await conn.scalar(select(func.pg_try_advisory_lock(key)))
            if not locked:
                continue
            try:
                job = await _start(conn, version_id, bucket)
                if job is None:
                    continue
                try:
                    await _write(conn, job, embed, store)
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    permanent = isinstance(exc, (ValueError, KeyError)) or (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code in {400, 422}
                    )
                    logger.warning("Vector job %s failed: %s", version_id, type(exc).__name__)
                    await _finish(conn, job, success=False, permanent=permanent)
                else:
                    await _finish(conn, job, success=True, permanent=False)
                    logger.info("Vector job %s complete (cleanup=%s)", version_id, job.cleanup)
                return True
            finally:
                async with conn.begin():
                    await conn.execute(select(func.pg_advisory_unlock(key)))
    return False
