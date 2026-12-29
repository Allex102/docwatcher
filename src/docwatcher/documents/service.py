from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from docwatcher.auth.access import AccessService
from docwatcher.config import Settings
from docwatcher.exceptions import Forbidden, IngestionConflict, StorageUnavailable
from docwatcher.infrastructure.unit_of_work import Repositories, UnitOfWork
from docwatcher.models import Document, DocumentVersion, IngestionEvent, Membership

from .enums import VersionStatus
from .repository import DocumentRepository


def check_bucket(doc: Document, bucket: str) -> None:
    # Documents predating bucket tracking have no recorded destination.
    if doc.delete_bucket is not None and doc.delete_bucket != bucket:
        raise StorageUnavailable


@dataclass(frozen=True)
class DocumentSession:
    tx: Repositories
    actor: Membership
    documents: DocumentRepository
    authenticated: bool

    def audit(self, action: str, document: UUID, version: UUID | None = None) -> None:
        if self.authenticated:
            self.tx.audit.by(self.actor, action, version, resource=document)


@dataclass(frozen=True)
class DocumentAccess:
    uow: UnitOfWork
    tenant: UUID
    owner: UUID
    settings: Settings
    session_id: UUID | None = None

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[DocumentSession]:
        async with self.uow.transaction() as tx:
            access = AccessService(tx)
            # The legacy fixture headers must never impersonate a real account.
            if self.session_id is None and (
                self.settings.app_env not in {"development", "testing"}
                or not await tx.users.is_fixture(self.owner)
            ):
                raise Forbidden
            member = await access.membership(self.tenant, self.owner, write=write)
            if self.session_id is not None:
                await access.active_session(member, self.session_id)
            yield DocumentSession(tx, member, tx.documents(member), self.session_id is not None)


@dataclass(frozen=True)
class ProcessingService:
    repo: DocumentRepository
    bucket: str
    settings: Settings

    async def reprocess(self, doc_id: UUID, number: int) -> DocumentVersion:
        """Serialize requests on the document, including versions with no outbox row."""
        doc = await self.repo.get(doc_id, lock=True)
        check_bucket(doc, self.bucket)
        version = await self.repo.version(doc, number)
        if version.status not in {
            VersionStatus.CHUNKED,
            VersionStatus.INDEXED,
            VersionStatus.FAILED,
            VersionStatus.UPLOADED,
        }:
            raise IngestionConflict
        event = await self.repo.event(version.id)
        if event is not None:
            if not event.dead or event.published_at is None or event.bucket != self.bucket:
                raise IngestionConflict
            await self.repo.remove_event(event)
        await self.repo.jobs.suspend(version.id)
        version.status = VersionStatus.PENDING
        version.error_code = None
        await self.repo.save(
            IngestionEvent(version_id=version.id, bucket=self.bucket, run_id=uuid4())
        )
        return version

    async def reindex(self, doc_id: UUID) -> int:
        doc = await self.repo.get(doc_id, lock=True)
        check_bucket(doc, self.bucket)
        versions = [v for v in await self.repo.versions(doc) if v.chunk_count]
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
            if version.status == VersionStatus.EMBEDDING and await self.repo.jobs.try_lock(
                version.id
            ):
                continue
            raise IngestionConflict
        for version in versions:
            version.status = VersionStatus.CHUNKED
            version.error_code = None
            await self.repo.jobs.enqueue(version, self.bucket, self.settings)
        return len(versions)
