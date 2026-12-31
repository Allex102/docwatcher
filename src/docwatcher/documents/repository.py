from datetime import timedelta
from uuid import UUID

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.access.predicates import readable
from docwatcher.exceptions import DocumentNotFound
from docwatcher.indexing.repository import VectorJobRepository
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import ChatTurn, Document, DocumentVersion, EvaluationRun, IngestionEvent
from docwatcher.models.documents import PendingUpload


class DocumentRepository:
    def __init__(self, session: AsyncSession, tenant: UUID, owner: UUID):
        self.session = session
        self.jobs = VectorJobRepository(session)
        self.tenant = tenant
        self.owner = owner
        self.owned = select(Document).where(
            Document.tenant_id == tenant, Document.owner_id == owner
        )

    async def get(self, doc_id: UUID, *, lock: bool = False, deleting: bool = False) -> Document:
        query = self.owned.where(Document.id == doc_id)
        if not deleting:
            query = query.where(Document.deleting.is_(False))
        if lock:
            query = query.with_for_update()
        doc = await self.session.scalar(query)
        if doc is None:
            raise DocumentNotFound
        return doc

    async def readable_document(self, doc_id: UUID) -> Document:
        doc = await self.session.scalar(
            select(Document).where(Document.id == doc_id, readable(self.tenant, self.owner))
        )
        if doc is None:
            raise DocumentNotFound
        return doc

    async def list_documents(
        self, limit: int, offset: int
    ) -> list[tuple[Document, DocumentVersion | None]]:
        latest_id = (
            select(DocumentVersion.id)
            .where(
                DocumentVersion.tenant_id == self.tenant, DocumentVersion.document_id == Document.id
            )
            .order_by(DocumentVersion.version.desc())
            .limit(1)
            .correlate(Document)
            .scalar_subquery()
        )
        query = (
            select(Document, DocumentVersion)
            .outerjoin(DocumentVersion, DocumentVersion.id == latest_id)
            .where(readable(self.tenant, self.owner))
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
        return [(doc, version) for doc, version in await self.session.execute(query)]

    def _versions(self, doc: Document) -> Select[tuple[DocumentVersion]]:
        return (
            select(DocumentVersion)
            .where(DocumentVersion.tenant_id == self.tenant, DocumentVersion.document_id == doc.id)
            .order_by(DocumentVersion.version.desc())
        )

    async def versions(self, doc: Document) -> list[DocumentVersion]:
        return list(await self.session.scalars(self._versions(doc)))

    async def next_version(self, doc: Document) -> int:
        latest = await self.session.scalar(self._versions(doc).limit(1))
        return latest.version + 1 if latest else 1

    async def version(self, doc: Document, number: int) -> DocumentVersion:
        version = await self.session.scalar(
            self._versions(doc).where(DocumentVersion.version == number)
        )
        if version is None:
            raise DocumentNotFound
        return version

    async def finish_upload(self, bucket: str, key: str) -> bool:
        result = await self.session.scalar(
            delete(PendingUpload)
            .where(
                PendingUpload.bucket == bucket,
                PendingUpload.object_key == key,
                PendingUpload.cleaning.is_(False),
            )
            .returning(PendingUpload.object_key)
        )
        return result is not None

    async def save(self, item: Document | DocumentVersion | PendingUpload | IngestionEvent) -> None:
        self.session.add(item)
        await self.session.flush()

    async def hide(self, doc: Document) -> None:
        doc.deleting = True
        for model in (ChatTurn, EvaluationRun):
            await self.session.execute(
                delete(model).where(
                    model.tenant_id == self.tenant,
                    model.documents.contains([str(doc.id)]),
                )
            )

    async def event(self, version_id: UUID) -> IngestionEvent | None:
        return await self.session.get(IngestionEvent, version_id)

    async def remove_event(self, event: IngestionEvent) -> None:
        await self.session.delete(event)
        await self.session.flush()

    async def retire_versions(self, doc: Document, delay: timedelta) -> list[str]:
        doc.delete_retry_at = func.now() + delay
        versions = await self.versions(doc)
        for version in versions:
            await self.jobs.retire(version.id)
        return [v.object_key for v in versions]


class CleanupRepository(Repository):
    async def claim_upload(self, bucket: str, key: str) -> bool:
        # Competes with finish_upload's DELETE. If it committed, the object is already in use.
        claimed = await self.db.scalar(
            update(PendingUpload)
            .where(PendingUpload.bucket == bucket, PendingUpload.object_key == key)
            .values(cleaning=True)
            .returning(PendingUpload.object_key)
        )
        return claimed is not None

    async def forget_upload(self, bucket: str, key: str) -> None:
        await self.db.execute(
            delete(PendingUpload).where(
                PendingUpload.bucket == bucket,
                PendingUpload.object_key == key,
                PendingUpload.cleaning.is_(True),
            )
        )

    async def stale_uploads(self, bucket: str, age: timedelta) -> list[str]:
        return list(
            await self.db.scalars(
                select(PendingUpload.object_key).where(
                    PendingUpload.bucket == bucket, PendingUpload.created_at < func.now() - age
                )
            )
        )

    async def claim_deletion(self, bucket: str, delay: timedelta) -> tuple[UUID, list[str]] | None:
        doc = await self.db.scalar(
            select(Document)
            .where(
                Document.deleting.is_(True),
                Document.delete_bucket == bucket,
                Document.delete_retry_at <= func.now(),
            )
            .order_by(Document.delete_retry_at, Document.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if doc is None:
            return None
        doc.delete_retry_at = func.now() + delay
        keys = await self.db.scalars(
            select(DocumentVersion.object_key)
            .where(
                DocumentVersion.tenant_id == doc.tenant_id, DocumentVersion.document_id == doc.id
            )
            .order_by(DocumentVersion.version.desc())
        )
        return doc.id, list(keys)

    async def purge(self, bucket: str, doc_id: UUID) -> None:
        doc = await self.db.scalar(
            select(Document)
            .where(
                Document.id == doc_id, Document.deleting.is_(True), Document.delete_bucket == bucket
            )
            .with_for_update()
        )
        if doc is not None:
            await self.db.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.tenant_id == doc.tenant_id,
                    DocumentVersion.document_id == doc.id,
                )
            )
            await self.db.delete(doc)
