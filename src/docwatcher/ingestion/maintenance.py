"""Run bounded cleanup independently of Kafka publishing and metric scraping."""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.auth.repository import prune_expired
from docwatcher.documents.cleanup import DocumentCleanup
from docwatcher.documents.storage import DocumentStorage
from docwatcher.infrastructure.unit_of_work import UnitOfWork

logger = logging.getLogger(__name__)


async def maintain(factory: async_sessionmaker[AsyncSession], storage: DocumentStorage) -> None:
    cleanup = DocumentCleanup(UnitOfWork(factory))
    while True:
        try:
            async with factory.begin() as db:
                expired = await prune_expired(db)
            recovered = await cleanup.recover_deletions(storage)
            if expired or recovered:
                logger.info("Maintenance: expired=%d recovered_deletions=%d", expired, recovered)
        except (SQLAlchemyError, OSError):
            logger.warning("Maintenance deferred: database unavailable")
        await asyncio.sleep(60)
