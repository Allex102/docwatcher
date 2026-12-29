"""Complete interrupted S3 operations without holding a connection across network I/O."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from anyio import to_thread
from sqlalchemy.exc import SQLAlchemyError

from docwatcher.exceptions import BucketNotFound, StorageUnavailable
from docwatcher.infrastructure.unit_of_work import UnitOfWork

from .storage import DocumentStorage

RETRY_DELAY = timedelta(minutes=5)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DocumentCleanup:
    uow: UnitOfWork

    async def discard(self, storage: DocumentStorage, key: str) -> None:
        # A failed cleanup must preserve the original upload error.
        try:
            await self._discard_upload(storage, key)
        except (SQLAlchemyError, StorageUnavailable, OSError):
            logger.error("Document storage cleanup deferred")

    async def _discard_upload(self, storage: DocumentStorage, key: str) -> None:
        async with self.uow.transaction() as tx:
            if not await tx.cleanup.claim_upload(storage.bucket, key):
                return
        try:
            await to_thread.run_sync(storage.remove, key)
        except BucketNotFound:
            # Upload may have failed before bucket creation.
            pass
        async with self.uow.transaction() as tx:
            await tx.cleanup.forget_upload(storage.bucket, key)

    async def recover_uploads(self, storage: DocumentStorage, *, apply: bool) -> int:
        async with self.uow.transaction() as tx:
            keys = await tx.cleanup.stale_uploads(storage.bucket, timedelta(hours=1))
        if apply:
            for key in keys:
                await self._discard_upload(storage, key)
        return len(keys)

    async def finish(self, storage: DocumentStorage, doc_id: UUID, keys: list[str]) -> None:
        # Keys are immutable and uploads are fenced by the committed tombstone.
        # A slow DELETE and a recovery attempt may both remove the same keys.
        for key in keys:
            await to_thread.run_sync(storage.remove, key)
        async with self.uow.transaction() as tx:
            await tx.cleanup.purge(storage.bucket, doc_id)

    async def recover_deletions(self, storage: DocumentStorage, limit: int = 20) -> int:
        completed = 0
        for _ in range(limit):
            async with self.uow.transaction() as tx:
                pending = await tx.cleanup.claim_deletion(storage.bucket, RETRY_DELAY)
            if pending is None:
                break
            try:
                await self.finish(storage, *pending)
            except StorageUnavailable:
                logger.warning("Document deletion deferred: storage unavailable")
            else:
                completed += 1
        return completed
