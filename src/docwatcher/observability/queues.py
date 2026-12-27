"""Periodic queue snapshots from the publisher. Scraping never runs SQL."""

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.models import IngestionEvent, VectorJob

from . import metrics

logger = logging.getLogger(__name__)


async def snapshot(db: AsyncSession, bucket: str) -> None:
    event = IngestionEvent
    unpublished, processing, dlq = (
        await db.execute(
            select(
                func.count().filter(event.published_at.is_(None), event.dead.is_(False)),
                func.count().filter(event.published_at.is_not(None), event.dead.is_(False)),
                func.count().filter(event.dead.is_(True), event.published_at.is_(None)),
            ).where(event.bucket == bucket)
        )
    ).one()
    indexing = await db.scalar(
        select(func.count())
        .select_from(VectorJob)
        .where(VectorJob.bucket == bucket, VectorJob.available_at.is_not(None))
    )
    for queue, size in (
        ("outbox", unpublished),
        ("ingestion", processing),
        ("dlq", dlq),
        ("indexing", indexing),
    ):
        metrics.pending.labels(queue).set(size or 0)
    metrics.queue_updated.set_to_current_time()


async def monitor(factory: async_sessionmaker[AsyncSession], bucket: str) -> None:
    while True:
        try:
            async with asyncio.timeout(3), factory() as db:
                await snapshot(db, bucket)
        except (SQLAlchemyError, OSError):
            logger.warning("Queue metrics unavailable")
        await asyncio.sleep(30)
