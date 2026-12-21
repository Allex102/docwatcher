"""Transactional outbox and version-scoped ingestion. No network I/O under row locks."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, PositiveInt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import StorageUnavailable
from docwatcher.ingestion.text import ExtractionError, extract, split_pages
from docwatcher.models import Document, DocumentChunk, DocumentVersion, IngestionEvent

MAX_ATTEMPTS = 3
Factory = async_sessionmaker[AsyncSession]


class Message(BaseModel):
    version_id: UUID
    attempt: PositiveInt
    error_code: str | None = None


@dataclass
class Job:
    session: AsyncSession
    event: IngestionEvent
    version: DocumentVersion


@asynccontextmanager
async def lock_job(factory: Factory, bucket: str, message: Message) -> AsyncIterator[Job | None]:
    # The same locks serialize result writes, retries, redelivery and document deletion.
    async with factory.begin() as session:
        row = (
            await session.execute(
                select(IngestionEvent, DocumentVersion)
                .join(DocumentVersion, DocumentVersion.id == IngestionEvent.version_id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    IngestionEvent.version_id == message.version_id,
                    IngestionEvent.bucket == bucket,
                    IngestionEvent.attempt == message.attempt,
                    IngestionEvent.dead.is_(message.error_code is not None),
                    IngestionEvent.available_at <= func.now(),
                    Document.deleting.is_(False),
                )
                .with_for_update()
            )
        ).one_or_none()
        yield Job(session, row[0], row[1]) if row else None


async def publish_batch(
    factory: Factory, bucket: str, send: Callable[[Message], Awaitable[None]]
) -> int:
    async with factory() as session:
        rows = (
            await session.execute(
                select(IngestionEvent, DocumentVersion.error_code)
                .join(DocumentVersion, DocumentVersion.id == IngestionEvent.version_id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    IngestionEvent.bucket == bucket,
                    IngestionEvent.published_at.is_(None),
                    IngestionEvent.available_at <= func.now(),
                    Document.deleting.is_(False),
                )
                .order_by(IngestionEvent.available_at)
                .limit(50)
            )
        ).all()
    for event, error in rows:
        message = Message(
            version_id=event.version_id,
            attempt=event.attempt,
            error_code=error if event.dead else None,
        )
        await send(message)
        # Kafka can deliver before this transaction. Never regress an advanced job.
        async with lock_job(factory, bucket, message) as job:
            if job:
                current, version = job.event, job.version
                current.published_at = func.now()
                if version.status == VersionStatus.UPLOADED:
                    version.status = VersionStatus.PENDING
    return len(rows)


async def process(
    factory: Factory, storage: DocumentStorage, settings: Settings, message: Message
) -> None:
    if message.error_code is not None:
        raise ValueError("Unexpected dead letter")
    async with lock_job(factory, storage.bucket, message) as job:
        if not job:
            return
        version = job.version
        version.status = VersionStatus.PROCESSING
        version.error_code = None

    try:
        data = await asyncio.to_thread(
            storage.read, version.object_key, version.size_bytes, version.content_hash
        )
        pages = await asyncio.to_thread(extract, version.filename, data)
        async with lock_job(factory, storage.bucket, message) as job:
            if not job:
                return
            job.version.status = VersionStatus.CHUNKING
        chunks = await asyncio.to_thread(
            split_pages, version.id, pages, settings.chunk_size, settings.chunk_overlap
        )
    except (StorageUnavailable, ExtractionError) as exc:
        async with lock_job(factory, storage.bucket, message) as job:
            if not job:
                return
            event, version = job.event, job.version
            retry = isinstance(exc, StorageUnavailable) and event.attempt < MAX_ATTEMPTS
            version.error_code = (
                "storage_unavailable"
                if isinstance(exc, StorageUnavailable)
                else "extraction_failed"
            )
            event.published_at = None
            if retry:
                event.available_at = func.now() + timedelta(seconds=2**event.attempt)
                event.attempt += 1
                version.status = VersionStatus.PENDING
            else:
                event.dead = True
                version.status = VersionStatus.FAILED
        return

    async with lock_job(factory, storage.bucket, message) as job:
        if not job:
            return
        event, version = job.event, job.version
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
        await job.session.delete(event)
