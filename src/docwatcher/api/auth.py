from datetime import UTC, datetime
from hmac import compare_digest
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.auth.access import active_session, audit, can_manage, membership, start_session
from docwatcher.auth.security import (
    decode,
    digest,
    hash_password,
    issue_tokens,
    unauthorized,
    verify_password,
)
from docwatcher.database import SessionDep
from docwatcher.dependencies.auth import AuthConfig, CurrentUser
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.handler import error_response
from docwatcher.middleware.limits import limit_auth
from docwatcher.models import AuditEvent, AuthSession, Invitation, Membership, Tenant, User
from docwatcher.schemas.auth import (
    AcceptInvite,
    Login,
    Profile,
    Refresh,
    Register,
    SessionInfo,
    TokenPair,
)

router = APIRouter(
    prefix="/api/v1/auth", tags=["auth"], dependencies=[Depends(limit_auth)], max_body_size=16384
)


async def create_user(db: SessionDep, email: str, password_hash: str) -> UUID:
    uid = await db.scalar(
        insert(User)
        .values(email=email, password_hash=password_hash)
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    if uid is None:
        raise HTTPException(409)
    return uid


@router.post("/register", status_code=201)
async def register(data: Register, settings: AuthConfig, db: SessionDep) -> TokenPair:
    uid = await create_user(db, data.email.lower(), await hash_password(data.password))
    tenant = Tenant(id=uuid4(), name=data.tenant_name)
    db.add(tenant)
    await db.flush()
    member = Membership(tenant_id=tenant.id, user_id=uid, role="owner")
    db.add(member)
    await db.flush()
    audit(db, member, "tenant.created", tenant.id)
    return start_session(db, member, settings)


@router.post("/login", response_model=TokenPair)
async def login(
    data: Login, request: Request, settings: AuthConfig, db: SessionDep
) -> TokenPair | Response:
    user = await db.scalar(select(User).where(User.email == data.email.lower()))
    valid = await verify_password(data.password, user.password_hash if user else None)
    if valid and user is not None:
        try:
            member = await membership(db, data.tenant_id, user.id)
        except Forbidden:
            failure = Forbidden.status_code
        else:
            return start_session(db, member, settings)
    else:
        failure = 401

    # An unverified caller cannot be recorded as the account owner. Only record
    # a target in the tenant to which the account actually belongs.
    if user is not None and await db.get(Membership, (data.tenant_id, user.id)) is not None:
        db.add(
            AuditEvent(
                tenant_id=data.tenant_id, actor_id=None, target_id=user.id, action="login.failed"
            )
        )
    # Return instead of raising so SessionDep commits the audit entry.
    if failure == 401:
        response = error_response(request, 401, "http_error", "Unauthorized")
        response.headers["WWW-Authenticate"] = "Bearer"
        return response
    return error_response(request, Forbidden.status_code, Forbidden.code, Forbidden.detail)


@router.post("/accept-invite", status_code=201)
async def accept_invite(data: AcceptInvite, settings: AuthConfig, db: SessionDep) -> TokenPair:
    token_digest = digest(data.token.get_secret_value())
    # Lock issuer before invitation, in the same order as admin revocation.
    issuer = (
        await db.execute(
            select(Invitation.tenant_id, Invitation.issuer_id).where(
                Invitation.digest == token_digest
            )
        )
    ).one_or_none()
    if issuer is None:
        raise Forbidden
    actor = await membership(db, issuer.tenant_id, issuer.issuer_id)
    invitation = await db.scalar(
        select(Invitation).where(Invitation.digest == token_digest).with_for_update()
    )
    if (
        invitation is None
        or invitation.expires_at <= datetime.now(UTC)
        or not can_manage(actor.role, invitation.role)
    ):
        raise Forbidden
    user = await db.scalar(select(User).where(User.email == invitation.email))
    if user is None:
        uid = await create_user(db, invitation.email, await hash_password(data.password))
    else:
        if not await verify_password(data.password, user.password_hash):
            raise unauthorized()
        uid = user.id
    member = await db.scalar(
        insert(Membership)
        .values(tenant_id=actor.tenant_id, user_id=uid, role=invitation.role)
        .on_conflict_do_nothing()
        .returning(Membership)
    )
    if member is None:
        raise HTTPException(409)
    await db.delete(invitation)
    audit(db, member, "invitation.accepted", invitation.id)
    return start_session(db, member, settings)


@router.post("/refresh", response_model=TokenPair)
async def refresh(
    data: Refresh, request: Request, settings: AuthConfig, db: SessionDep
) -> TokenPair | Response:
    token = data.refresh_token.get_secret_value()
    claims = decode(token, "refresh", settings)
    member = await membership(db, claims.tid, claims.sub)
    session = await active_session(db, member, claims.sid, exclusive=True)
    if not compare_digest(digest(token), session.refresh_digest):
        # Return a response so the transaction commits the revocation on replay.
        session.revoked_at = datetime.now(UTC)
        audit(db, member, "session.replay", session.id)
        response = error_response(request, 401, "invalid_refresh", "Unauthorized")
        response.headers["WWW-Authenticate"] = "Bearer"
        return response
    return issue_tokens(session, settings)


@router.get("/me")
async def me(current: CurrentUser) -> Profile:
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


@router.post("/logout", status_code=204)
async def logout(current: CurrentUser, db: SessionDep) -> None:
    current.session.revoked_at = datetime.now(UTC)
    audit(db, current.member, "session.logout", current.session.id)


@router.get("/sessions", response_model=list[SessionInfo])
async def sessions(current: CurrentUser, db: SessionDep) -> list[AuthSession]:
    return list(
        await db.scalars(
            select(AuthSession)
            .where(
                AuthSession.tenant_id == current.member.tenant_id,
                AuthSession.user_id == current.member.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > datetime.now(UTC),
            )
            .order_by(AuthSession.created_at.desc())
            .limit(100)
        )
    )


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, current: CurrentUser, db: SessionDep) -> None:
    session = await active_session(db, current.member, session_id, exclusive=True)
    session.revoked_at = datetime.now(UTC)
    audit(db, current.member, "session.revoked", session_id)
