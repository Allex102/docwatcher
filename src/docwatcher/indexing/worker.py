"""One session advisory lock per version. No transaction spans model or Qdrant I/O."""

import json
import logging
from datetime import timedelta
from time import monotonic
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from docwatcher.indexing.embeddings import Embeddings, ModelMismatch
from docwatcher.indexing.repository import VectorJobRepository
from docwatcher.infrastructure.qdrant import Qdrant
from docwatcher.infrastructure.tei import TEI
from docwatcher.infrastructure.unit_of_work import repository_transaction
from docwatcher.models import VectorJob
from docwatcher.observability import metrics

logger = logging.getLogger(__name__)


class Superseded(Exception):
    """The worker lost the PostgreSQL connection or its task was replaced."""


async def _start(
    conn: AsyncConnection, version_id: UUID, collection: str, bucket: str
) -> VectorJob | None:
    async with repository_transaction(conn, VectorJobRepository) as jobs:
        return await jobs.claim(version_id, collection, bucket)


async def _check(conn: AsyncConnection, job: VectorJob) -> None:
    if conn.invalidated or conn.closed:
        raise Superseded
    async with repository_transaction(conn, VectorJobRepository) as jobs:
        if not await jobs.current(job):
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
    async with repository_transaction(conn, VectorJobRepository) as jobs:
        if await jobs.register_collection(job) != job.model:
            raise ModelMismatch("Select a new collection for this revision")
    await store.ensure()
    offset = 0
    while True:
        await _check(conn, job)
        async with repository_transaction(conn, VectorJobRepository) as jobs:
            chunks = await jobs.chunk_batch(job, offset, embed.batch_size)
        if chunks is None:
            raise Superseded
        if not chunks:
            break
        vectors = await embed.encode([c.content for c in chunks])
        await _check(conn, job)
        await store.upsert(job, chunks, vectors, job.model)
        offset += len(chunks)
    await _check(conn, job)
    await store.cleanup(job)
    await _check(conn, job)


async def _finish(conn: AsyncConnection, job: VectorJob, error: str | None) -> None:
    if conn.invalidated or conn.closed:
        raise Superseded
    retry = None
    if error and (job.cleanup or error == "indexing_unavailable"):
        retry = timedelta(seconds=min(300, 2 ** min(9, job.attempt + 1)))
    async with repository_transaction(conn, VectorJobRepository) as jobs:
        if not await jobs.finish(job, error, retry):
            raise Superseded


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
        async with repository_transaction(conn, VectorJobRepository) as jobs:
            ids = await jobs.due(bucket, store.collection)
        for version_id, collection in ids:
            async with repository_transaction(conn, VectorJobRepository) as jobs:
                locked = await jobs.acquire_worker_lock(version_id)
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
                    async with repository_transaction(conn, VectorJobRepository) as jobs:
                        await jobs.release_worker_lock(version_id)
    return False
