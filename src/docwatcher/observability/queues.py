"""Periodic queue snapshots from the publisher. Scraping never runs SQL."""

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.database import DATABASE_ERRORS

from . import metrics
from .repository import QueueRepository

logger = logging.getLogger(__name__)


async def snapshot(db: AsyncSession, bucket: str) -> None:
    counts = await QueueRepository(db).pending(bucket)
    for queue, size in counts.items():
        metrics.pending.labels(queue).set(size)
    metrics.queue_updated.set_to_current_time()


async def monitor(factory: async_sessionmaker[AsyncSession], bucket: str) -> None:
    while True:
        try:
            async with asyncio.timeout(3), factory() as db:
                await snapshot(db, bucket)
        except DATABASE_ERRORS:
            logger.warning("Queue metrics unavailable")
        await asyncio.sleep(30)
