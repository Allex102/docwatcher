from sqlalchemy import func, select

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import IngestionEvent, VectorJob


class QueueRepository(Repository):
    async def pending(self, bucket: str) -> dict[str, int]:
        """Read all queue sizes from one PostgreSQL snapshot."""
        indexing = (
            select(func.count())
            .select_from(VectorJob)
            .where(VectorJob.bucket == bucket, VectorJob.available_at.is_not(None))
            .scalar_subquery()
        )
        event = IngestionEvent
        unpublished, processing, dlq, indexing_count = (
            await self.db.execute(
                select(
                    func.count().filter(event.published_at.is_(None), event.dead.is_(False)),
                    func.count().filter(event.published_at.is_not(None), event.dead.is_(False)),
                    func.count().filter(event.dead.is_(True), event.published_at.is_(None)),
                    indexing,
                ).where(event.bucket == bucket)
            )
        ).one()
        return {
            "outbox": unpublished,
            "ingestion": processing,
            "dlq": dlq,
            "indexing": indexing_count,
        }
