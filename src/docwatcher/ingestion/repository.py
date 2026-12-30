"""Outbox row locks and chunk persistence within the caller's transaction."""

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import Select, delete, func, or_, select

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.dto.ingestion import Chunk
from docwatcher.indexing.repository import VectorJobRepository
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import Document, DocumentChunk, DocumentVersion, IngestionEvent

from .message import Message


@dataclass
class LockedJob(Repository):
    event: IngestionEvent
    version: DocumentVersion

    def release(self) -> None:
        self.event.lease_id = None
        self.event.lease_until = None

    def mark_published(self) -> None:
        self.event.published_at = func.now()

    def lease(self, lease_id: UUID, duration: timedelta) -> None:
        self.event.lease_id = lease_id
        self.event.lease_until = func.now() + duration

    def defer(self, delay: timedelta) -> None:
        self.event.available_at = func.now() + delay

    async def finish(self, chunks: list[Chunk], settings: Settings) -> None:
        """Replace the previous run and switch queues atomically."""
        version = self.version
        if version.chunk_count:
            await self.db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.tenant_id == version.tenant_id,
                    DocumentChunk.document_id == version.document_id,
                    DocumentChunk.version == version.version,
                )
            )
        attributes = {
            "format": Path(version.filename).suffix.lower().lstrip("."),
            "strategy": "characters-v1",
            "chunk_size": settings.chunk_size,
            "overlap": settings.chunk_overlap,
        }
        self.db.add_all(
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
                attributes=attributes,
            )
            for chunk in chunks
        )
        version.chunk_count = len(chunks)
        version.status = VersionStatus.CHUNKED
        await VectorJobRepository(self.db).enqueue(version, self.event.bucket, settings)
        await self.db.delete(self.event)


class IngestionRepository(Repository):
    def _jobs(self, bucket: str) -> Select[tuple[IngestionEvent, DocumentVersion]]:
        return (
            select(IngestionEvent, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.id == IngestionEvent.version_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(IngestionEvent.bucket == bucket, Document.deleting.is_(False))
        )

    async def lock(self, bucket: str, message: Message, lease: UUID | None) -> LockedJob | None:
        query = self._jobs(bucket).where(
            IngestionEvent.version_id == message.version_id,
            IngestionEvent.run_id == message.run_id,
            IngestionEvent.attempt == message.attempt,
            IngestionEvent.dead.is_(message.error_code is not None),
            IngestionEvent.available_at <= func.now(),
        )
        if lease is not None:
            query = query.where(IngestionEvent.lease_id == lease)
        else:
            # A delivery can beat its publisher's acknowledgement. Only a worker
            # lease (published_at set) should prevent another worker starting.
            query = query.where(
                or_(
                    IngestionEvent.published_at.is_(None),
                    IngestionEvent.lease_until.is_(None),
                    IngestionEvent.lease_until <= func.now(),
                )
            )
        row = (await self.db.execute(query.with_for_update())).one_or_none()
        return LockedJob(self.db, row[0], row[1]) if row else None

    def _stale(self, bucket: str, age: timedelta) -> Select[tuple[IngestionEvent, DocumentVersion]]:
        return self._jobs(bucket).where(
            IngestionEvent.dead.is_(False),
            IngestionEvent.published_at.is_not(None),
            or_(
                IngestionEvent.lease_until <= func.now(),
                (IngestionEvent.lease_until.is_(None))
                & (IngestionEvent.published_at <= func.now() - age),
            ),
        )

    async def count_stale(self, bucket: str, age: timedelta) -> int:
        query = select(func.count()).select_from(self._stale(bucket, age).subquery())
        return await self.db.scalar(query) or 0

    async def lock_stale(self, bucket: str, age: timedelta, limit: int) -> list[LockedJob]:
        query = (
            self._stale(bucket, age)
            .order_by(IngestionEvent.published_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return [
            LockedJob(self.db, event, version) for event, version in await self.db.execute(query)
        ]

    async def reserve(self, bucket: str, lease: UUID, duration: timedelta) -> Message | None:
        query = (
            self._jobs(bucket)
            .where(
                IngestionEvent.published_at.is_(None),
                IngestionEvent.available_at <= func.now(),
                or_(IngestionEvent.lease_until.is_(None), IngestionEvent.lease_until <= func.now()),
            )
            .order_by(IngestionEvent.available_at, IngestionEvent.version_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        row = (await self.db.execute(query)).one_or_none()
        if not row:
            return None
        event, version = row
        LockedJob(self.db, event, version).lease(lease, duration)
        return Message(
            version_id=event.version_id,
            run_id=event.run_id,
            attempt=event.attempt,
            error_code=version.error_code if event.dead else None,
        )
