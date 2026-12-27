from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.auth.security import issue_tokens, unauthorized
from docwatcher.config import Settings
from docwatcher.exceptions import Forbidden
from docwatcher.models import AuditEvent, AuthSession, Invitation, Membership, Tenant
from docwatcher.schemas.auth import TokenPair


def can_manage(actor: str, role: str) -> bool:
    return (actor == "owner" and role in {"admin", "editor", "viewer"}) or (
        actor == "admin" and role in {"editor", "viewer"}
    )


def audit(
    db: AsyncSession,
    member: Membership,
    action: str,
    target: UUID | None = None,
    *,
    resource: UUID | None = None,
) -> None:
    db.add(
        AuditEvent(
            tenant_id=member.tenant_id,
            actor_id=member.user_id,
            action=action,
            target_id=target,
            resource_id=resource,
        )
    )


async def membership(
    db: AsyncSession, tenant: UUID, user: UUID, *, write: bool = False
) -> Membership:
    # A suspension locks the tenant exclusively before revoking its sessions.
    # Hold the shared lock for the SQL operation, never for model inference.
    member = await db.scalar(
        select(Membership)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(
            Membership.tenant_id == tenant, Membership.user_id == user, Tenant.suspended.is_(False)
        )
        .with_for_update(read=True)
    )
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
    db: AsyncSession, member: Membership, sid: UUID, *, exclusive: bool = False
) -> AuthSession:
    query = select(AuthSession).where(
        AuthSession.id == sid,
        AuthSession.tenant_id == member.tenant_id,
        AuthSession.user_id == member.user_id,
    )
    # Avoid lock upgrades when two sessions concurrently revoke each other.
    if exclusive:
        query = query.with_for_update().execution_options(populate_existing=True)
    session = await db.scalar(query)
    if session is None or session.revoked_at or session.expires_at <= datetime.now(UTC):
        raise unauthorized()
    return session


def start_session(db: AsyncSession, member: Membership, settings: Settings) -> TokenPair:
    session = AuthSession(
        id=uuid4(),
        tenant_id=member.tenant_id,
        user_id=member.user_id,
        expires_at=datetime.now(UTC) + timedelta(days=settings.jwt_refresh_token_expire_days),
    )
    tokens = issue_tokens(session, settings)
    db.add(session)
    audit(db, member, "session.created", session.id)
    return tokens


async def revoke_access(db: AsyncSession, target: Membership, *, invitations: bool) -> None:
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.tenant_id == target.tenant_id,
            AuthSession.user_id == target.user_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    if not invitations:
        return
    await db.execute(
        delete(Invitation).where(
            Invitation.tenant_id == target.tenant_id, Invitation.issuer_id == target.user_id
        )
    )


async def managed_member(db: AsyncSession, actor: Membership, user_id: UUID) -> Membership:
    if actor.user_id == user_id:
        raise Forbidden
    # Check permissions before attempting to lock another administrator's row.
    scope = select(Membership).where(
        Membership.tenant_id == actor.tenant_id, Membership.user_id == user_id
    )
    role = await db.scalar(scope.with_only_columns(Membership.role))
    if role is None:
        raise HTTPException(404)
    if not can_manage(actor.role, role):
        raise Forbidden
    target = await db.scalar(scope.with_for_update())
    if target is None:
        raise HTTPException(404)
    if not can_manage(actor.role, target.role):
        raise Forbidden
    return target
