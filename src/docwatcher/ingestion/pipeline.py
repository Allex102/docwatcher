import asyncio
import json
import logging
from datetime import timedelta
from pathlib import Path
from random import uniform
from time import monotonic
from uuid import uuid4

from sqlalchemy import delete, func

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import ExtractionError, StorageUnavailable
from docwatcher.indexing.repository import VectorJobRepository
from docwatcher.ingestion.enums import RetryPolicy
from docwatcher.ingestion.message import Message
from docwatcher.ingestion.outbox import Factory, lock_job
from docwatcher.ingestion.parser import parse
from docwatcher.models import DocumentChunk
from docwatcher.observability import metrics

logger = logging.getLogger("docwatcher.ingestion")


def retry_delay(attempt: int) -> timedelta:
    base = 2**attempt
    return timedelta(seconds=min(60, base + uniform(0, base * 0.2)))


async def process(
    factory: Factory, storage: DocumentStorage, settings: Settings, message: Message
) -> None:
    started = monotonic()
    result = "interrupted"
    try:
        result = await _process(factory, storage, settings, message)
    finally:
        metrics.jobs.labels("ingestion", result).observe(monotonic() - started)
        logger.info(
            json.dumps(
                {
                    "event": "ingestion",
                    "version_id": str(message.version_id),
                    "attempt": message.attempt,
                    "result": result,
                    "duration_ms": round((monotonic() - started) * 1000),
                }
            )
        )


async def _process(
    factory: Factory, storage: DocumentStorage, settings: Settings, message: Message
) -> str:
    if message.error_code is not None:
        raise ValueError("Unexpected dead letter")
    lease = uuid4()
    async with lock_job(factory, storage.bucket, message) as job:
        if not job:
            return "skipped"
        job.event.published_at = func.now()
        job.event.lease_id = lease
        job.event.lease_until = func.now() + timedelta(seconds=settings.ingestion_timeout + 60)
        version = job.version
        version.status = VersionStatus.PROCESSING
        version.error_code = None

    async def start_chunking() -> bool:
        async with lock_job(factory, storage.bucket, message, lease) as current:
            if not current:
                return False
            current.version.status = VersionStatus.CHUNKING
            return True

    try:
        async with asyncio.timeout(settings.ingestion_timeout):
            data = await asyncio.to_thread(
                storage.read, version.object_key, version.size_bytes, version.content_hash
            )
            chunks = await parse(
                data, Path(version.filename).suffix.lower(), version.id, settings, start_chunking
            )
            if chunks is None:
                return "skipped"
    except (StorageUnavailable, ExtractionError, TimeoutError) as exc:
        async with lock_job(factory, storage.bucket, message, lease) as job:
            if not job:
                return "skipped"
            event, version = job.event, job.version
            job.release()
            event.published_at = None
            if isinstance(exc, StorageUnavailable):
                version.error_code = "storage_unavailable"
                if event.attempt < RetryPolicy.MAX_ATTEMPTS:
                    event.available_at = func.now() + retry_delay(event.attempt)
                    event.attempt += 1
                    version.status = VersionStatus.PENDING
                    return "retry"
            elif isinstance(exc, TimeoutError):
                version.error_code = "ingestion_timeout"
            else:
                version.error_code = "extraction_failed"
            event.dead = True
            version.status = VersionStatus.FAILED
            return version.error_code

    async with lock_job(factory, storage.bucket, message, lease) as job:
        if not job:
            return "skipped"
        event, version = job.event, job.version
        if version.chunk_count:
            await job.session.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id == version.tenant_id,
                    DocumentChunk.document_id == version.document_id,
                    DocumentChunk.version == version.version,
                )
            )
        job.session.add_all(
            [
                DocumentChunk(
                    id=chunk.id,
                    tenant_id=version.tenant_id,
                    document_id=version.document_id,
                    version=version.version,
                    chunk_index=chunk.index,
                    page_number=chunk.page,
                    start_offset=chunk.start,
                    end_offset=chunk.end,
                    content=chunk.content,
                    content_hash=chunk.digest,
                    attributes={
                        "format": Path(version.filename).suffix.lower().lstrip("."),
                        "strategy": "characters-v1",
                        "chunk_size": settings.chunk_size,
                        "overlap": settings.chunk_overlap,
                    },
                )
                for chunk in chunks
            ]
        )
        version.chunk_count = len(chunks)
        version.status = VersionStatus.CHUNKED
        await VectorJobRepository(job.session).enqueue(version, storage.bucket, settings)
        await job.session.delete(event)
    return "chunked"
