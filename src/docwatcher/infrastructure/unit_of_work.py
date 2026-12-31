from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from docwatcher.access.repository import GrantRepository, GroupRepository
from docwatcher.administration.repository import MembershipRepository, TenantRepository
from docwatcher.audit.repository import AuditRepository
from docwatcher.auth.repository import InvitationRepository, SessionRepository, UserRepository
from docwatcher.config import Settings
from docwatcher.documents.repository import CleanupRepository, DocumentRepository
from docwatcher.evaluation.repository import EvaluationRepository
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import Membership
from docwatcher.rag.repository import RAGRepository


@asynccontextmanager
async def repository_transaction[T: Repository](
    bind: AsyncConnection | AsyncEngine, repository: type[T]
) -> AsyncIterator[T]:
    """Run one worker step, optionally on the connection holding its advisory lock."""
    async with AsyncSession(bind, expire_on_commit=False) as db, db.begin():
        yield repository(db)


class Repositories:
    """All repositories in a transaction share one session and identity map."""

    def __init__(self, db: AsyncSession):
        self._db = db
        self.users = UserRepository(db)
        self.sessions = SessionRepository(db)
        self.invitations = InvitationRepository(db)
        self.members = MembershipRepository(db)
        self.tenants = TenantRepository(db)
        self.groups = GroupRepository(db)
        self.grants = GrantRepository(db)
        self.audit = AuditRepository(db)
        self.cleanup = CleanupRepository(db)
        self.evaluations = EvaluationRepository(db)

    def rag(self, actor: Membership, settings: Settings) -> RAGRepository:
        return RAGRepository(self._db, settings, actor.tenant_id, actor.user_id)

    def documents(self, actor: Membership) -> DocumentRepository:
        return DocumentRepository(self._db, actor.tenant_id, actor.user_id)


class UnitOfWork:
    def __init__(self, factory: async_sessionmaker[AsyncSession]):
        self._factory = factory

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Repositories]:
        async with self._factory.begin() as db:
            yield Repositories(db)
