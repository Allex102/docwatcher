from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from docwatcher.auth.dto import TokenPair
from docwatcher.auth.security import Claims, issue_tokens
from docwatcher.config import Settings
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.auth import NotFound, Unauthorized
from docwatcher.infrastructure.unit_of_work import Repositories, UnitOfWork
from docwatcher.models import AuthSession, Membership, Tenant, User


def can_manage(actor: str, role: str) -> bool:
    return (actor == "owner" and role in {"admin", "editor", "viewer"}) or (
        actor == "admin" and role in {"editor", "viewer"}
    )


@dataclass(frozen=True)
class Principal:
    member: Membership
    auth_session: AuthSession
    user: User


@dataclass(frozen=True)
class AccessService:
    tx: Repositories

    async def membership(self, tenant: UUID, user: UUID, *, write: bool = False) -> Membership:
        member = await self.tx.members.active_tenant_member(tenant, user)
        if (
            member is None
            or member.blocked
            or member.role not in {"owner", "admin", "editor", "viewer"}
        ):
            raise Forbidden
        if write and member.role == "viewer":
            raise Forbidden
        return member

    async def active_session(
        self, member: Membership, sid: UUID, *, exclusive: bool = False
    ) -> AuthSession:
        session = await self.tx.sessions.get(member, sid, exclusive=exclusive)
        if session is None or session.revoked_at or session.expires_at <= datetime.now(UTC):
            raise Unauthorized
        return session

    async def principal(self, claims: Claims) -> Principal:
        member = await self.membership(claims.tid, claims.sub)
        session = await self.active_session(member, claims.sid)
        user = await self.tx.users.get(claims.sub)
        if user is None:
            raise Unauthorized
        return Principal(member, session, user)

    async def platform_member(self, claims: Claims) -> Membership:
        current = await self.principal(claims)
        if not current.user.is_superadmin:
            raise Forbidden
        return current.member

    def start_session(self, member: Membership, settings: Settings) -> TokenPair:
        session = AuthSession(
            id=uuid4(),
            tenant_id=member.tenant_id,
            user_id=member.user_id,
            expires_at=datetime.now(UTC) + timedelta(days=settings.jwt_refresh_token_expire_days),
        )
        tokens = issue_tokens(session, settings)
        self.tx.sessions.add(session)
        self.tx.audit.by(member, "session.created", session.id)
        return tokens

    async def managed_member(self, actor: Membership, user: UUID) -> Membership:
        if actor.user_id == user:
            raise Forbidden
        # Reject unauthorized lock attempts, then recheck after acquiring the lock.
        role = await self.tx.members.role(actor.tenant_id, user)
        if role is None:
            raise NotFound
        if not can_manage(actor.role, role):
            raise Forbidden
        target = await self.tx.members.lock(actor.tenant_id, user)
        if target is None:
            raise NotFound
        if not can_manage(actor.role, target.role):
            raise Forbidden
        return target

    async def revoke_access(self, tenant: UUID, user: UUID | None = None) -> None:
        await self.tx.sessions.revoke(tenant, user)
        await self.tx.invitations.revoke(tenant, user)


@dataclass(frozen=True)
class Authorized:
    """Resolve the acting principal in the same transaction as the operation."""

    uow: UnitOfWork
    claims: Claims

    @asynccontextmanager
    async def account(self) -> AsyncIterator[tuple[Repositories, Principal]]:
        async with self.uow.transaction() as tx:
            yield tx, await AccessService(tx).principal(self.claims)

    @asynccontextmanager
    async def admin(self) -> AsyncIterator[tuple[Repositories, Membership]]:
        async with self.account() as (tx, current):
            if current.member.role not in {"owner", "admin"}:
                raise Forbidden
            yield tx, current.member

    @asynccontextmanager
    async def platform(self) -> AsyncIterator[tuple[Repositories, Membership]]:
        async with self.uow.transaction() as tx:
            yield tx, await AccessService(tx).platform_member(self.claims)

    @asynccontextmanager
    async def platform_change(
        self, target: UUID
    ) -> AsyncIterator[tuple[Repositories, Membership, Tenant]]:
        async with self.uow.transaction() as tx:
            tenant = await tx.tenants.lock_for_change(self.claims.tid, target, self.claims.sub)
            # Recheck membership, session and privileges after any wait for tenant locks.
            actor = await AccessService(tx).platform_member(self.claims)
            if tenant is None:
                raise NotFound
            yield tx, actor, tenant
