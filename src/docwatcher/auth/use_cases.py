from dataclasses import dataclass
from datetime import UTC, datetime
from hmac import compare_digest
from uuid import UUID

from pydantic import SecretStr

from docwatcher.config import Settings
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.auth import Conflict, RefreshReplay, Unauthorized
from docwatcher.infrastructure.unit_of_work import Repositories, UnitOfWork
from docwatcher.models import Membership

from .access import AccessService, Authorized, can_manage
from .dto import Profile, SessionInfo, TokenPair
from .security import decode, digest, hash_password, issue_tokens, verify_password


async def create_user(tx: Repositories, email: str, password: SecretStr) -> UUID:
    uid = await tx.users.create(email, await hash_password(password))
    if uid is None:
        raise Conflict
    return uid


async def join(tx: Repositories, tenant: UUID, user: UUID, role: str) -> Membership:
    member = await tx.members.create(tenant, user, role)
    if member is None:
        raise Conflict
    return member


@dataclass(frozen=True)
class AuthUseCases:
    uow: UnitOfWork
    settings: Settings

    async def register(self, tenant_name: str, email: str, password: SecretStr) -> TokenPair:
        async with self.uow.transaction() as tx:
            uid = await create_user(tx, email.lower(), password)
            tenant = await tx.tenants.create(tenant_name)
            member = await join(tx, tenant, uid, "owner")
            tx.audit.by(member, "tenant.created", tenant)
            return AccessService(tx).start_session(member, self.settings)

    async def login(self, tenant: UUID, email: str, password: SecretStr) -> TokenPair:
        async with self.uow.transaction() as tx:
            access = AccessService(tx)
            user = await tx.users.by_email(email.lower())
            valid = await verify_password(password, user.password_hash if user else None)
            if valid and user is not None:
                try:
                    member = await access.membership(tenant, user.id)
                except Forbidden:
                    pass
                else:
                    return access.start_session(member, self.settings)
            # Never attribute an unverified login to the target account.
            if user is not None and await tx.members.role(tenant, user.id) is not None:
                tx.audit.record(tenant, None, "login.failed", user.id)
        # Commit the failed attempt before reporting the error.
        if valid:
            raise Forbidden
        raise Unauthorized

    async def accept_invite(self, token: SecretStr, password: SecretStr) -> TokenPair:
        token_digest = digest(token.get_secret_value())
        async with self.uow.transaction() as tx:
            access = AccessService(tx)
            # Lock issuer before invitation, in the same order as admin revocation.
            issuer = await tx.invitations.issuer(token_digest)
            if issuer is None:
                raise Forbidden
            actor = await access.membership(*issuer)
            invitation = await tx.invitations.lock(token_digest)
            if (
                invitation is None
                or invitation.expires_at <= datetime.now(UTC)
                or not can_manage(actor.role, invitation.role)
            ):
                raise Forbidden
            user = await tx.users.by_email(invitation.email)
            if user is None:
                uid = await create_user(tx, invitation.email, password)
            else:
                if not await verify_password(password, user.password_hash):
                    raise Unauthorized
                uid = user.id
            member = await join(tx, actor.tenant_id, uid, invitation.role)
            if not await tx.invitations.cancel(actor.tenant_id, actor.user_id, invitation.id):
                raise Forbidden
            tx.audit.by(member, "invitation.accepted", invitation.id)
            return access.start_session(member, self.settings)

    async def refresh(self, refresh_token: SecretStr) -> TokenPair:
        token = refresh_token.get_secret_value()
        claims = decode(token, "refresh", self.settings)
        async with self.uow.transaction() as tx:
            access = AccessService(tx)
            member = await access.membership(claims.tid, claims.sub)
            session = await access.active_session(member, claims.sid, exclusive=True)
            if compare_digest(digest(token), session.refresh_digest):
                return issue_tokens(session, self.settings)
            session.revoked_at = datetime.now(UTC)
            tx.audit.by(member, "session.replay", session.id)
        # Raising inside the transaction would undo the replay revocation.
        raise RefreshReplay


@dataclass(frozen=True)
class AccountUseCases:
    access: Authorized

    async def me(self) -> Profile:
        async with self.access.account() as (_, current):
            member = current.member
            return Profile(
                session_id=current.session.id,
                user_id=member.user_id,
                tenant_id=member.tenant_id,
                email=current.user.email,
                role=member.role,
                blocked=member.blocked,
                is_superadmin=current.user.is_superadmin,
            )

    async def logout(self) -> None:
        async with self.access.account() as (tx, current):
            current.session.revoked_at = datetime.now(UTC)
            tx.audit.by(current.member, "session.logout", current.session.id)

    async def sessions(self) -> list[SessionInfo]:
        async with self.access.account() as (tx, current):
            return await tx.sessions.active(current.member)

    async def revoke_session(self, session_id: UUID) -> None:
        async with self.access.account() as (tx, current):
            session = await AccessService(tx).active_session(
                current.member, session_id, exclusive=True
            )
            session.revoked_at = datetime.now(UTC)
            tx.audit.by(current.member, "session.revoked", session_id)
