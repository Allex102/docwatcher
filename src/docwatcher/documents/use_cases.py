from dataclasses import dataclass
from typing import BinaryIO
from uuid import UUID, uuid4

from anyio import to_thread

from docwatcher.documents.storage import DocumentStorage
from docwatcher.documents.validation import inspect_file
from docwatcher.dto.documents import DocumentDetails, DocumentSummary, VersionData
from docwatcher.exceptions.base import StorageUnavailable
from docwatcher.models import Document, DocumentVersion, IngestionEvent
from docwatcher.models.documents import PendingUpload

from .cleanup import RETRY_DELAY, DocumentCleanup
from .mappers import details, summary, version_data
from .service import DocumentAccess, ProcessingService, check_bucket


@dataclass(frozen=True)
class DocumentUseCases:
    access: DocumentAccess
    storage: DocumentStorage | None
    cleanup: DocumentCleanup

    async def upload(
        self, filename: str, stream: BinaryIO, doc_id: UUID | None = None
    ) -> VersionData:
        target = doc_id or uuid4()
        key = f"{self.access.tenant}/{target}/{uuid4()}"
        storage = self.storage
        async with self.access.transaction(write=True) as scope:
            if not storage:
                raise StorageUnavailable
            if doc_id is not None:
                check_bucket(await scope.documents.get(target), storage.bucket)

        # Inspect only authorized uploads, without holding a connection or membership locks.
        info = await to_thread.run_sync(inspect_file, filename, stream)
        async with self.access.transaction(write=True) as scope:
            if doc_id is not None:
                check_bucket(await scope.documents.get(target), storage.bucket)
            await scope.documents.save(PendingUpload(bucket=storage.bucket, object_key=key))

        try:
            await to_thread.run_sync(storage.put, key, stream, info.size)
            async with self.access.transaction(write=True) as scope:
                repo = scope.documents
                if not await repo.finish_upload(storage.bucket, key):
                    raise StorageUnavailable
                if doc_id is None:
                    doc = Document(
                        id=target,
                        tenant_id=self.access.tenant,
                        owner_id=self.access.owner,
                        title=info.name,
                        delete_bucket=storage.bucket,
                    )
                    await repo.save(doc)
                    number = 1
                else:
                    # Recheck access and deletion after PUT, then serialize version numbering.
                    doc = await repo.get(target, lock=True)
                    check_bucket(doc, storage.bucket)
                    doc.delete_bucket = storage.bucket
                    number = await repo.next_version(doc)
                version = DocumentVersion(
                    tenant_id=self.access.tenant,
                    document_id=target,
                    version=number,
                    filename=info.name,
                    object_key=key,
                    size_bytes=info.size,
                    content_hash=info.digest,
                )
                await repo.save(version)
                await repo.save(IngestionEvent(version_id=version.id, bucket=storage.bucket))
                return version_data(version)
        except Exception:
            await self.cleanup.discard(storage, key)
            raise

    async def download(self, doc_id: UUID, number: int) -> tuple[str, bytes]:
        async with self.access.transaction() as scope:
            repo = scope.documents
            if not self.storage:
                raise StorageUnavailable
            doc = await repo.readable_document(doc_id)
            check_bucket(doc, self.storage.bucket)
            version = await repo.version(doc, number)
            filename, version_id = version.filename, version.id
            key, size, digest = version.object_key, version.size_bytes, version.content_hash
        content = await to_thread.run_sync(self.storage.read, key, size, digest)
        # Storage I/O runs outside the transaction. Access may have changed.
        async with self.access.transaction() as scope:
            repo = scope.documents
            check_bucket(await repo.readable_document(doc_id), self.storage.bucket)
            scope.audit("document.downloaded", doc_id, version_id)
        return filename, content

    async def list_documents(self, limit: int, offset: int) -> list[DocumentSummary]:
        async with self.access.transaction() as scope:
            repo = scope.documents
            return [
                summary(doc, latest) for doc, latest in await repo.list_documents(limit, offset)
            ]

    async def details(self, doc_id: UUID) -> DocumentDetails:
        async with self.access.transaction() as scope:
            repo = scope.documents
            doc = await repo.readable_document(doc_id)
            return details(doc, await repo.versions(doc))

    async def delete(self, doc_id: UUID) -> None:
        # Commit the tombstone first. A failed cleanup can then be retried safely.
        async with self.access.transaction(write=True) as scope:
            repo = scope.documents
            if not self.storage:
                raise StorageUnavailable
            doc = await repo.get(doc_id, lock=True, deleting=True)
            if not doc.deleting:
                scope.audit("document.deleted", doc_id)
            await repo.hide(doc)
            # Pre-migration documents acquire a bucket on explicit DELETE only.
            doc.delete_bucket = doc.delete_bucket or self.storage.bucket
            bucket = doc.delete_bucket
            keys = await repo.retire_versions(doc, RETRY_DELAY)
        if bucket != self.storage.bucket:
            raise StorageUnavailable
        await self.cleanup.finish(self.storage, doc_id, keys)

    async def reprocess(self, doc_id: UUID, number: int) -> VersionData:
        async with self.access.transaction(write=True) as scope:
            repo = scope.documents
            if not self.storage:
                raise StorageUnavailable
            service = ProcessingService(repo, self.storage.bucket, self.access.settings)
            return version_data(await service.reprocess(doc_id, number))

    async def reindex(self, doc_id: UUID) -> int:
        async with self.access.transaction(write=True) as scope:
            repo = scope.documents
            if not self.storage:
                raise StorageUnavailable
            service = ProcessingService(repo, self.storage.bucket, self.access.settings)
            return await service.reindex(doc_id)
