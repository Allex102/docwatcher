import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import BinaryIO
from uuid import UUID, uuid4

from anyio import to_thread
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.files import inspect_file
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.storage import DocumentStorage, StorageUnavailable
from docwatcher.models import Document, DocumentVersion


class DocumentService:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        storage: DocumentStorage | None,
        tenant: UUID,
        owner: UUID,
    ):
        self.factory = factory
        self.storage = storage
        self.tenant = tenant
        self.owner = owner

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[DocumentRepository]:
        async with self.factory.begin() as session:
            repo = DocumentRepository(session, self.tenant, self.owner)
            await repo.check_membership()
            yield repo

    @asynccontextmanager
    async def upload_transaction(
        self, storage: DocumentStorage
    ) -> AsyncIterator[tuple[DocumentRepository, list[DocumentVersion]]]:
        pending: list[DocumentVersion] = []
        try:
            async with self.transaction() as repo:
                yield repo, pending
        except Exception:
            # A lost COMMIT response can mean success. Only remove confirmed orphans.
            for version in pending:
                try:
                    async with self.factory() as session:
                        if await session.get(DocumentVersion, version.id) is None:
                            await to_thread.run_sync(storage.remove, version.object_key)
                except (SQLAlchemyError, StorageUnavailable, OSError):
                    logging.getLogger(__name__).error("Document storage cleanup failed")
            raise

    async def upload(
        self, filename: str, stream: BinaryIO, doc_id: UUID | None = None
    ) -> DocumentVersion:
        if not self.storage:
            raise StorageUnavailable
        info = await to_thread.run_sync(inspect_file, filename, stream)
        async with self.upload_transaction(self.storage) as (repo, pending):
            if doc_id is None:
                doc = Document(tenant_id=self.tenant, owner_id=self.owner, title=info.name)
                await repo.save(doc)
                number = 1
            else:
                doc = await repo.get(doc_id, lock=True)
                number = await repo.next_version(doc)
            key = f"{self.tenant}/{doc.id}/{uuid4()}"
            version = DocumentVersion(
                tenant_id=self.tenant,
                document_id=doc.id,
                version=number,
                filename=info.name,
                object_key=key,
                size_bytes=info.size,
                content_hash=info.digest,
            )
            await repo.save(version)
            pending.append(version)
            await to_thread.run_sync(self.storage.put, key, stream, info.size)
            return version

    async def list_documents(self, limit: int, offset: int) -> list[Document]:
        async with self.transaction() as repo:
            return await repo.list_documents(limit, offset)

    async def details(self, doc_id: UUID) -> tuple[Document, list[DocumentVersion]]:
        async with self.transaction() as repo:
            doc = await repo.get(doc_id)
            return doc, await repo.versions(doc)

    async def delete(self, doc_id: UUID) -> None:
        if not self.storage:
            raise StorageUnavailable
        # Commit the tombstone first. A failed cleanup can then be retried safely.
        async with self.transaction() as repo:
            doc = await repo.get(doc_id, lock=True, deleting=True)
            doc.deleting = True
        async with self.transaction() as repo:
            doc = await repo.get(doc_id, lock=True, deleting=True)
            for version in await repo.versions(doc):
                await to_thread.run_sync(self.storage.remove, version.object_key)
            await repo.purge(doc)
