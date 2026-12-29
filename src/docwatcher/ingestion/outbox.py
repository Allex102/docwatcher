"""Short PostgreSQL transactions around at-least-once delivery."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.enums import VersionStatus
from docwatcher.ingestion.message import Message
from docwatcher.models import Document, DocumentVersion, IngestionEvent

Factory = async_sessionmaker[AsyncSession]
PUBLISH_LEASE = timedelta(seconds=60)
STALE_AFTER = timedelta(minutes=15)


@dataclass
class Job:
    session: AsyncSession
    event: IngestionEvent
    version: DocumentVersion

    def release(self) -> None:
        self.event.lease_id = None
        self.event.lease_until = None


def _jobs(bucket: str) -> Select[tuple[IngestionEvent, DocumentVersion]]:
    return (
        select(IngestionEvent, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.id == IngestionEvent.version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(IngestionEvent.bucket == bucket, Document.deleting.is_(False))
    )


@asynccontextmanager
async def lock_job(
    factory: Factory, bucket: str, message: Message, lease: UUID | None = None
) -> AsyncIterator[Job | None]:
    """Reject obsolete deliveries and results from a superseded lease."""
    query = _jobs(bucket).where(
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
    async with factory.begin() as session:
        row = (await session.execute(query.with_for_update())).one_or_none()
        yield Job(session, row[0], row[1]) if row else None


async def recover(factory: Factory, bucket: str, *, apply: bool = False) -> int:
    """Count or requeue abandoned deliveries without consuming a storage retry."""
    query = _jobs(bucket).where(
        IngestionEvent.dead.is_(False),
        IngestionEvent.published_at.is_not(None),
        or_(
            IngestionEvent.lease_until <= func.now(),
            (IngestionEvent.lease_until.is_(None))
            & (IngestionEvent.published_at <= func.now() - STALE_AFTER),
        ),
    )
    if not apply:
        async with factory() as session:
            return await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    count = 0
    batch = query.order_by(IngestionEvent.published_at).limit(100).with_for_update(skip_locked=True)
    while True:
        async with factory.begin() as session:
            rows = (await session.execute(batch)).all()
            for event, version in rows:
                Job(session, event, version).release()
                event.published_at = None
                event.available_at = func.now()
                version.status = VersionStatus.PENDING
        count += len(rows)
        if len(rows) < 100:
            return count


async def _reserve(factory: Factory, bucket: str, lease: UUID) -> Message | None:
    query = (
        _jobs(bucket)
        .where(
            IngestionEvent.published_at.is_(None),
            IngestionEvent.available_at <= func.now(),
            or_(IngestionEvent.lease_until.is_(None), IngestionEvent.lease_until <= func.now()),
        )
        .order_by(IngestionEvent.available_at, IngestionEvent.version_id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    async with factory.begin() as session:
        row = (await session.execute(query)).one_or_none()
        if not row:
            return None
        event, version = row
        event.lease_id = lease
        event.lease_until = func.now() + PUBLISH_LEASE
        return Message(
            version_id=event.version_id,
            run_id=event.run_id,
            attempt=event.attempt,
            error_code=version.error_code if event.dead else None,
        )


async def publish_batch(
    factory: Factory, bucket: str, send: Callable[[Message], Awaitable[None]]
) -> int:
    """Reserve each delivery just before sending, never hold locks across Kafka I/O."""
    count = 0
    while count < 50:
        lease = uuid4()
        message = await _reserve(factory, bucket, lease)
        if message is None:
            break
        try:
            await send(message)
        except Exception:
            async with lock_job(factory, bucket, message, lease) as job:
                if job:
                    job.release()
            raise
        async with lock_job(factory, bucket, message, lease) as job:
            if job:
                job.release()
                job.event.published_at = func.now()
                if job.version.status == VersionStatus.UPLOADED:
                    job.version.status = VersionStatus.PENDING
        count += 1
    return count
