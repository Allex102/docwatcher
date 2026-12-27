from uuid import UUID, uuid4

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.auth.access import active_session, audit, membership
from docwatcher.auth.acl import readable
from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.exceptions import DocumentNotFound, IngestionConflict
from docwatcher.models import ChatTurn, Document, DocumentVersion, IngestionEvent, Membership
from docwatcher.models.documents import PendingUpload
from docwatcher.models.indexing import enqueue, lock_key, suspend


class DocumentRepository:
    def __init__(self, session: AsyncSession, tenant: UUID, owner: UUID):
        self.session = session
        self.tenant = tenant
        self.owner = owner
        self.member: Membership | None = None
        self.owned = select(Document).where(
            Document.tenant_id == tenant, Document.owner_id == owner
        )

    async def check_membership(
        self, session_id: UUID | None = None, *, write: bool = False
    ) -> None:
        member = await membership(self.session, self.tenant, self.owner, write=write)
        if session_id is not None:
            await active_session(self.session, member, session_id)
            self.member = member

    def audit_document(self, action: str, doc_id: UUID, version_id: UUID | None = None) -> None:
        if self.member is not None:
            audit(self.session, self.member, action, version_id, resource=doc_id)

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

    async def list_documents(self, limit: int, offset: int) -> list[Document]:
        query = (
            select(Document)
            .where(readable(self.tenant, self.owner))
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

    async def save(self, item: Document | DocumentVersion | PendingUpload | IngestionEvent) -> None:
        self.session.add(item)
        await self.session.flush()

    async def hide(self, doc: Document) -> None:
        doc.deleting = True
        await self.session.execute(
            delete(ChatTurn).where(
                ChatTurn.tenant_id == self.tenant,
                ChatTurn.documents.contains([str(doc.id)]),
            )
        )

    async def purge(self, doc: Document) -> None:
        await self.session.execute(
            delete(DocumentVersion).where(
                DocumentVersion.tenant_id == self.tenant, DocumentVersion.document_id == doc.id
            )
        )
        await self.session.delete(doc)

    async def reprocess(self, doc_id: UUID, number: int, bucket: str) -> DocumentVersion:
        """Serialize requests on the document, including versions with no outbox row."""
        doc = await self.get(doc_id, lock=True)
        version = await self.version(doc, number)
        if version.status not in {
            VersionStatus.CHUNKED,
            VersionStatus.INDEXED,
            VersionStatus.FAILED,
            VersionStatus.UPLOADED,
        }:
            raise IngestionConflict
        event = await self.session.get(IngestionEvent, version.id)
        if event is not None:
            if not event.dead or event.published_at is None or event.bucket != bucket:
                raise IngestionConflict
            await self.session.delete(event)
            await self.session.flush()
        await suspend(self.session, version.id)
        version.status = VersionStatus.PENDING
        version.error_code = None
        await self.save(IngestionEvent(version_id=version.id, bucket=bucket, run_id=uuid4()))
        return version

    async def reindex(self, doc_id: UUID, bucket: str, settings: Settings) -> int:
        doc = await self.get(doc_id, lock=True)
        versions = [v for v in await self.versions(doc) if v.chunk_count]
        if not versions:
            raise IngestionConflict
        for version in versions:
            if version.status in {VersionStatus.CHUNKED, VersionStatus.INDEXED}:
                continue
            if version.status == VersionStatus.FAILED and version.error_code in {
                "indexing_failed",
                "indexing_configuration",
            }:
                continue
            # A crashed worker may have left EMBEDDING in a retired collection.
            if version.status == VersionStatus.EMBEDDING and await self.session.scalar(
                select(func.pg_try_advisory_xact_lock(lock_key(version.id)))
            ):
                continue
            raise IngestionConflict
        for version in versions:
            version.status = VersionStatus.CHUNKED
            version.error_code = None
            await enqueue(self.session, version, bucket, settings)
        return len(versions)
