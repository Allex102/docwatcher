"""Run bounded cleanup independently of Kafka publishing and metric scraping."""

import asyncio
import logging

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.deletion import recover_deletions
from docwatcher.documents.storage import DocumentStorage
from docwatcher.models import AuthSession, Invitation

logger = logging.getLogger(__name__)


async def prune_expired(db: AsyncSession, limit: int = 500) -> int:
    count = 0
    for model in (AuthSession, Invitation):
        expired = (
            select(model.id)
            .where(model.expires_at <= func.now())
            .order_by(model.expires_at, model.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        removed = await db.scalars(
            delete(model)
            .where(model.id.in_(expired))
            .returning(model.id)
            .execution_options(synchronize_session=False)
        )
        count += len(removed.all())
    return count


async def maintain(factory: async_sessionmaker[AsyncSession], storage: DocumentStorage) -> None:
    while True:
        try:
            async with factory.begin() as db:
                expired = await prune_expired(db)
            recovered = await recover_deletions(factory, storage)
            if expired or recovered:
                logger.info("Maintenance: expired=%d recovered_deletions=%d", expired, recovered)
        except (SQLAlchemyError, OSError):
            logger.warning("Maintenance deferred: database unavailable")
        await asyncio.sleep(60)
