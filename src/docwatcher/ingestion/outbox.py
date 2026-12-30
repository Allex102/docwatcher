"""Short PostgreSQL transactions around at-least-once delivery."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.enums import VersionStatus
from docwatcher.ingestion.message import Message
from docwatcher.ingestion.repository import IngestionRepository, LockedJob

Factory = async_sessionmaker[AsyncSession]
PUBLISH_LEASE = timedelta(seconds=60)
STALE_AFTER = timedelta(minutes=15)


@asynccontextmanager
async def lock_job(
    factory: Factory, bucket: str, message: Message, lease: UUID | None = None
) -> AsyncIterator[LockedJob | None]:
    """Reject obsolete deliveries and results from a superseded lease."""
    async with factory.begin() as db:
        yield await IngestionRepository(db).lock(bucket, message, lease)


async def recover(factory: Factory, bucket: str, *, apply: bool = False) -> int:
    """Count or requeue abandoned deliveries without consuming a storage retry."""
    if not apply:
        async with factory() as db:
            return await IngestionRepository(db).count_stale(bucket, STALE_AFTER)
    count = 0
    batch_size = 100
    while True:
        async with factory.begin() as db:
            jobs = await IngestionRepository(db).lock_stale(bucket, STALE_AFTER, batch_size)
            for job in jobs:
                job.release()
                job.event.published_at = None
                job.defer(timedelta())
                job.version.status = VersionStatus.PENDING
        count += len(jobs)
        if len(jobs) < batch_size:
            return count


async def publish_batch(
    factory: Factory, bucket: str, send: Callable[[Message], Awaitable[None]]
) -> int:
    """Reserve each delivery just before sending, never hold locks across Kafka I/O."""
    count = 0
    while count < 50:
        lease = uuid4()
        async with factory.begin() as db:
            message = await IngestionRepository(db).reserve(bucket, lease, PUBLISH_LEASE)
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
                job.mark_published()
                if job.version.status == VersionStatus.UPLOADED:
                    job.version.status = VersionStatus.PENDING
        count += 1
    return count
