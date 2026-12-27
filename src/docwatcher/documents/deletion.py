"""Finish committed document deletions, including interrupted requests."""

import logging
from datetime import timedelta
from uuid import UUID

from anyio import to_thread
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import StorageUnavailable
from docwatcher.models import Document

Factory = async_sessionmaker[AsyncSession]
RETRY_DELAY = timedelta(minutes=5)
logger = logging.getLogger(__name__)


async def finish_deletion(
    factory: Factory, storage: DocumentStorage, doc_id: UUID, keys: list[str]
) -> None:
    # Keys are immutable and uploads are fenced by the committed tombstone.
    # A slow DELETE and a recovery attempt may both remove the same keys.
    for key in keys:
        await to_thread.run_sync(storage.remove, key)
    async with factory.begin() as db:
        doc = await db.scalar(
            select(Document)
            .where(
                Document.id == doc_id,
                Document.deleting.is_(True),
                Document.delete_bucket == storage.bucket,
            )
            .with_for_update()
        )
        if doc is not None:
            await DocumentRepository(db, doc.tenant_id, doc.owner_id).purge(doc)


async def recover_deletions(factory: Factory, storage: DocumentStorage, limit: int = 20) -> int:
    completed = 0
    for _ in range(limit):
        async with factory.begin() as db:
            doc = await db.scalar(
                select(Document)
                .where(
                    Document.deleting.is_(True),
                    Document.delete_bucket == storage.bucket,
                    Document.delete_retry_at <= func.now(),
                )
                .order_by(Document.delete_retry_at, Document.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if doc is None:
                break
            doc_id = doc.id
            doc.delete_retry_at = func.now() + RETRY_DELAY
            repo = DocumentRepository(db, doc.tenant_id, doc.owner_id)
            keys = [v.object_key for v in await repo.versions(doc)]
        try:
            await finish_deletion(factory, storage, doc_id, keys)
        except StorageUnavailable:
            logger.warning("Document deletion deferred: storage unavailable")
        else:
            completed += 1
    return completed
