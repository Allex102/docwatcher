from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.exceptions.base import AppError
from docwatcher.models import Document, DocumentVersion, Membership
from docwatcher.models.documents import PendingUpload


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"
    detail = "Access denied"


class DocumentNotFound(AppError):
    status_code = 404
    code = "document_not_found"
    detail = "Document not found"


class DocumentRepository:
    def __init__(self, session: AsyncSession, tenant: UUID, owner: UUID):
        self.session = session
        self.tenant = tenant
        self.owner = owner
        self.scope = select(Document).where(
            Document.tenant_id == tenant, Document.owner_id == owner
        )

    async def check_membership(self) -> None:
        if await self.session.get(Membership, (self.tenant, self.owner)) is None:
            raise Forbidden

    async def get(self, doc_id: UUID, *, lock: bool = False, deleting: bool = False) -> Document:
        query = self.scope.where(Document.id == doc_id)
        if not deleting:
            query = query.where(Document.deleting.is_(False))
        if lock:
            query = query.with_for_update()
        doc = await self.session.scalar(query)
        if doc is None:
            raise DocumentNotFound
        return doc

    async def list_documents(self, limit: int, offset: int) -> list[Document]:
        query = (
            self.scope.where(Document.deleting.is_(False))
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
        return list(await self.session.scalars(query))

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

    async def save(self, item: Document | DocumentVersion | PendingUpload) -> None:
        self.session.add(item)
        await self.session.flush()

    async def purge(self, doc: Document) -> None:
        await self.session.execute(
            delete(DocumentVersion).where(
                DocumentVersion.tenant_id == self.tenant, DocumentVersion.document_id == doc.id
            )
        )
        await self.session.delete(doc)
