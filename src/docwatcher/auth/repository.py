from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import AuthSession, Invitation, Membership, User

from .dto import SessionInfo


class UserRepository(Repository):
    async def create(self, email: str, password_hash: str) -> UUID | None:
        return await self.db.scalar(
            insert(User)
            .values(email=email, password_hash=password_hash)
            .on_conflict_do_nothing(index_elements=[User.email])
            .returning(User.id)
        )

    async def get(self, user_id: UUID) -> User | None:
        return await self.db.get(User, user_id)

    async def by_email(self, email: str) -> User | None:
        return await self.db.scalar(select(User).where(User.email == email))

    async def is_fixture(self, user_id: UUID) -> bool:
        return await self.db.scalar(select(User.password_hash).where(User.id == user_id)) == "!"


class SessionRepository(Repository):
    def add(self, session: AuthSession) -> None:
        self.db.add(session)

    async def get(
        self, member: Membership, sid: UUID, *, exclusive: bool = False
    ) -> AuthSession | None:
        query = select(AuthSession).where(
            AuthSession.id == sid,
            AuthSession.tenant_id == member.tenant_id,
            AuthSession.user_id == member.user_id,
        )
        # Avoid lock upgrades when two sessions concurrently revoke each other.
        if exclusive:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self.db.scalar(query)

    async def active(self, member: Membership) -> list[SessionInfo]:
        rows = await self.db.execute(
            select(AuthSession.id, AuthSession.created_at, AuthSession.expires_at)
            .where(
                AuthSession.tenant_id == member.tenant_id,
                AuthSession.user_id == member.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > datetime.now(UTC),
            )
            .order_by(AuthSession.created_at.desc())
            .limit(100)
        )
        return [SessionInfo(*row) for row in rows.tuples()]

    async def revoke(self, tenant: UUID, user: UUID | None = None) -> None:
        query = update(AuthSession).where(
            AuthSession.tenant_id == tenant, AuthSession.revoked_at.is_(None)
        )
        if user is not None:
            query = query.where(AuthSession.user_id == user)
        await self.db.execute(query.values(revoked_at=datetime.now(UTC)))


class InvitationRepository(Repository):
    def add(self, invitation: Invitation) -> None:
        self.db.add(invitation)

    async def issuer(self, token_digest: str) -> tuple[UUID, UUID] | None:
        row = (
            await self.db.execute(
                select(Invitation.tenant_id, Invitation.issuer_id).where(
                    Invitation.digest == token_digest
                )
            )
        ).one_or_none()
        return (row.tenant_id, row.issuer_id) if row else None

    async def lock(self, token_digest: str) -> Invitation | None:
        return await self.db.scalar(
            select(Invitation).where(Invitation.digest == token_digest).with_for_update()
        )

    async def pending(
        self, tenant: UUID, issuer: UUID | None, limit: int, offset: int
    ) -> list[Invitation]:
        query = select(Invitation).where(
            Invitation.tenant_id == tenant, Invitation.expires_at > datetime.now(UTC)
        )
        if issuer is not None:
            query = query.where(Invitation.issuer_id == issuer)
        return list(
            await self.db.scalars(
                query.order_by(Invitation.created_at.desc(), Invitation.id)
                .limit(limit)
                .offset(offset)
            )
        )

    async def cancel(self, tenant: UUID, issuer: UUID | None, invitation_id: UUID) -> bool:
        query = delete(Invitation).where(
            Invitation.id == invitation_id, Invitation.tenant_id == tenant
        )
        if issuer is not None:
            query = query.where(Invitation.issuer_id == issuer)
        return await self.db.scalar(query.returning(Invitation.id)) is not None

    async def revoke(self, tenant: UUID, issuer: UUID | None = None) -> None:
        query = delete(Invitation).where(Invitation.tenant_id == tenant)
        if issuer is not None:
            query = query.where(Invitation.issuer_id == issuer)
        await self.db.execute(query)


async def prune_expired(db: AsyncSession, limit: int = 500) -> int:
    count = 0
    for model in (AuthSession, Invitation):
        expired = (
            select(model.id)
            .where(model.expires_at <= func.now())
            .order_by(model.expires_at, model.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        removed = await db.scalars(
            delete(model)
            .where(model.id.in_(expired))
            .returning(model.id)
            .execution_options(synchronize_session=False)
        )
        count += len(removed.all())
    return count
