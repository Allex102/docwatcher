import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import BinaryIO
from uuid import UUID, uuid4

from anyio import to_thread
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.config import Settings
from docwatcher.documents.deletion import RETRY_DELAY, finish_deletion
from docwatcher.documents.recovery import discard_upload
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.storage import DocumentStorage
from docwatcher.documents.validation import inspect_file
from docwatcher.exceptions.base import StorageUnavailable
from docwatcher.models import Document, DocumentVersion, IngestionEvent
from docwatcher.models.documents import PendingUpload
from docwatcher.models.indexing import retire


class DocumentService:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        storage: DocumentStorage | None,
        tenant: UUID,
        owner: UUID,
        settings: Settings,
        *,
        session_id: UUID | None = None,
    ):
        self.session_id = session_id
        self.factory = factory
        self.storage = storage
        self.tenant = tenant
        self.owner = owner
        self.settings = settings

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[DocumentRepository]:
        async with self.factory.begin() as session:
            repo = DocumentRepository(session, self.tenant, self.owner)
            await repo.check_membership(self.session_id, write=write)
            yield repo

    async def upload(
        self, filename: str, stream: BinaryIO, doc_id: UUID | None = None
    ) -> DocumentVersion:
        target = doc_id or uuid4()
        key = f"{self.tenant}/{target}/{uuid4()}"
        async with self.transaction(write=True) as repo:
            storage = self.storage
            if not storage:
                raise StorageUnavailable
            if doc_id is not None:
                await repo.get(target)
            info = await to_thread.run_sync(inspect_file, filename, stream)
            await repo.save(PendingUpload(bucket=storage.bucket, object_key=key))

        try:
            await to_thread.run_sync(storage.put, key, stream, info.size)
            async with self.transaction(write=True) as repo:
                if not await repo.finish_upload(storage.bucket, key):
                    raise StorageUnavailable
                if doc_id is None:
                    doc = Document(
                        id=target,
                        tenant_id=self.tenant,
                        owner_id=self.owner,
                        title=info.name,
                        delete_bucket=storage.bucket,
                    )
                    await repo.save(doc)
                    number = 1
                else:
                    # Recheck access and deletion after PUT, then serialize version numbering.
                    doc = await repo.get(target, lock=True)
                    if doc.delete_bucket not in (None, storage.bucket):
                        raise StorageUnavailable
                    doc.delete_bucket = storage.bucket
                    number = await repo.next_version(doc)
                version = DocumentVersion(
                    tenant_id=self.tenant,
                    document_id=target,
                    version=number,
                    filename=info.name,
                    object_key=key,
                    size_bytes=info.size,
                    content_hash=info.digest,
                )
                await repo.save(version)
                await repo.save(IngestionEvent(version_id=version.id, bucket=storage.bucket))
                return version
        except Exception:
            try:
                await discard_upload(self.factory, storage, key)
            except (SQLAlchemyError, StorageUnavailable, OSError):
                logging.getLogger(__name__).error("Document storage cleanup deferred")
            raise

    async def download(self, doc_id: UUID, number: int) -> tuple[str, bytes]:
        async with self.transaction() as repo:
            if not self.storage:
                raise StorageUnavailable
            doc = await repo.readable_document(doc_id)
            version = await repo.version(doc, number)
            filename, version_id = version.filename, version.id
            key, size, digest = version.object_key, version.size_bytes, version.content_hash
        content = await to_thread.run_sync(self.storage.read, key, size, digest)
        # Storage I/O runs outside the transaction. Access may have changed.
        async with self.transaction() as repo:
            await repo.readable_document(doc_id)
            repo.audit_document("document.downloaded", doc_id, version_id)
        return filename, content

    async def list_documents(self, limit: int, offset: int) -> list[Document]:
        async with self.transaction() as repo:
            return await repo.list_documents(limit, offset)

    async def details(self, doc_id: UUID) -> tuple[Document, list[DocumentVersion]]:
        async with self.transaction() as repo:
            doc = await repo.readable_document(doc_id)
            return doc, await repo.versions(doc)

    async def delete(self, doc_id: UUID) -> None:
        # Commit the tombstone first. A failed cleanup can then be retried safely.
        async with self.transaction(write=True) as repo:
            if not self.storage:
                raise StorageUnavailable
            doc = await repo.get(doc_id, lock=True, deleting=True)
            if not doc.deleting:
                repo.audit_document("document.deleted", doc_id)
            await repo.hide(doc)
            # Pre-migration documents acquire a bucket on explicit DELETE only.
            doc.delete_bucket = doc.delete_bucket or self.storage.bucket
            bucket = doc.delete_bucket
            doc.delete_retry_at = func.now() + RETRY_DELAY
            versions = await repo.versions(doc)
            for version in versions:
                await retire(repo.session, version.id)
            keys = [version.object_key for version in versions]
        if bucket != self.storage.bucket:
            raise StorageUnavailable
        await finish_deletion(self.factory, self.storage, doc_id, keys)

    async def reprocess(self, doc_id: UUID, number: int) -> DocumentVersion:
        async with self.transaction(write=True) as repo:
            if not self.storage:
                raise StorageUnavailable
            return await repo.reprocess(doc_id, number, self.storage.bucket)

    async def reindex(self, doc_id: UUID) -> int:
        async with self.transaction(write=True) as repo:
            if not self.storage:
                raise StorageUnavailable
            return await repo.reindex(doc_id, self.storage.bucket, self.settings)
