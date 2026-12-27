from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete, select, update

from docwatcher.auth.access import audit, can_manage, managed_member, revoke_access
from docwatcher.auth.security import digest
from docwatcher.database import SessionDep
from docwatcher.dependencies.auth import Admin, Superadmin
from docwatcher.exceptions import Forbidden
from docwatcher.models import (
    AuditEvent,
    AuthSession,
    Document,
    DocumentGrant,
    Invitation,
    Membership,
    Tenant,
    User,
)
from docwatcher.schemas.auth import (
    ChangeMember,
    ChangeTenant,
    DocumentInfo,
    Event,
    InvitationInfo,
    InvitationToken,
    Invite,
    Member,
    TenantInfo,
    TransferDocument,
)

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], max_body_size=16384)


@router.post("/invitations", status_code=201)
async def invite(data: Invite, actor: Admin, db: SessionDep) -> InvitationToken:
    if not can_manage(actor.role, data.role):
        raise Forbidden
    token = token_urlsafe(32)
    invitation = Invitation(
        id=uuid4(),
        issuer_id=actor.user_id,
        tenant_id=actor.tenant_id,
        email=data.email.lower(),
        role=data.role,
        digest=digest(token),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(invitation)
    audit(db, actor, f"invitation.created.{data.role}", invitation.id)
    return InvitationToken(id=invitation.id, token=token, expires_at=invitation.expires_at)


@router.get("/invitations", response_model=list[InvitationInfo])
async def invitations(
    actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Invitation]:
    query = select(Invitation).where(
        Invitation.tenant_id == actor.tenant_id, Invitation.expires_at > datetime.now(UTC)
    )
    if actor.role != "owner":
        query = query.where(Invitation.issuer_id == actor.user_id)
    return list(
        await db.scalars(
            query.order_by(Invitation.created_at.desc(), Invitation.id).limit(limit).offset(offset)
        )
    )


@router.delete("/invitations/{invitation_id}", status_code=204)
async def cancel(invitation_id: UUID, actor: Admin, db: SessionDep) -> None:
    query = delete(Invitation).where(
        Invitation.id == invitation_id, Invitation.tenant_id == actor.tenant_id
    )
    if actor.role != "owner":
        query = query.where(Invitation.issuer_id == actor.user_id)
    if await db.scalar(query.returning(Invitation.id)) is None:
        raise HTTPException(404)
    audit(db, actor, "invitation.revoked", invitation_id)


@router.get("/members")
async def members(
    actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Member]:
    rows = await db.execute(
        select(Membership.user_id, Membership.role, Membership.blocked, User.email)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == actor.tenant_id)
        .order_by(User.email)
        .limit(limit)
        .offset(offset)
    )
    return [Member.model_validate(row._mapping) for row in rows]


@router.patch("/members/{user_id}", status_code=204)
async def edit_member(user_id: UUID, data: ChangeMember, actor: Admin, db: SessionDep) -> None:
    if data.role and not can_manage(actor.role, data.role):
        raise Forbidden
    member = await managed_member(db, actor, user_id)
    role_changed = data.role is not None and member.role != data.role
    blocking = data.blocked is True and not member.blocked
    if data.role and role_changed:
        member.role = data.role
        audit(db, actor, f"member.role.{data.role}", user_id)
    if data.blocked is not None and data.blocked != member.blocked:
        member.blocked = data.blocked
        audit(db, actor, "member.blocked" if data.blocked else "member.unblocked", user_id)
    if blocking or role_changed:
        await revoke_access(db, member, invitations=True)


@router.delete("/members/{user_id}/sessions", status_code=204)
async def revoke_sessions(user_id: UUID, actor: Admin, db: SessionDep) -> None:
    member = await managed_member(db, actor, user_id)
    await revoke_access(db, member, invitations=False)
    audit(db, actor, "member.sessions_revoked", user_id)


@router.get("/audit", response_model=list[Event])
async def audit_events(
    actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[AuditEvent]:
    return list(
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.tenant_id == actor.tenant_id)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id)
            .limit(limit)
            .offset(offset)
        )
    )


@router.get("/documents", response_model=list[DocumentInfo])
async def documents(
    actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Document]:
    return list(
        await db.scalars(
            select(Document)
            .where(Document.tenant_id == actor.tenant_id, Document.deleting.is_(False))
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
    )


@router.post("/documents/{document_id}/transfer", status_code=204)
async def transfer_document(
    document_id: UUID, data: TransferDocument, actor: Admin, db: SessionDep
) -> None:
    if data.owner_id in {actor.user_id, data.previous_owner_id}:
        raise Forbidden
    # Serialize with role changes and unblocking. Lock members before documents,
    # as document writers do. No ownership changes outside the actor's scope.
    rows = await db.scalars(
        select(Membership)
        .where(
            Membership.tenant_id == actor.tenant_id,
            Membership.user_id.in_([data.previous_owner_id, data.owner_id]),
        )
        .order_by(Membership.user_id)
        .with_for_update(read=True)
    )
    members_by_id = {m.user_id: m for m in rows}
    previous = members_by_id.get(data.previous_owner_id)
    recipient = members_by_id.get(data.owner_id)
    if previous is None or recipient is None:
        raise HTTPException(404)
    if (
        not can_manage(actor.role, previous.role)
        or not can_manage(actor.role, recipient.role)
        or recipient.role == "viewer"
        or recipient.blocked
        or await db.scalar(select(User.password_hash).where(User.id == recipient.user_id)) == "!"
    ):
        raise Forbidden
    if not previous.blocked:
        raise HTTPException(409)
    doc = await db.scalar(
        select(Document)
        .where(
            Document.id == document_id,
            Document.tenant_id == actor.tenant_id,
            Document.deleting.is_(False),
        )
        .with_for_update()
    )
    if doc is None:
        raise HTTPException(404)
    if doc.owner_id != previous.user_id:
        raise HTTPException(409)
    # A new owner explicitly chooses who can see existing and future versions.
    await db.execute(
        delete(DocumentGrant).where(
            DocumentGrant.tenant_id == actor.tenant_id, DocumentGrant.document_id == doc.id
        )
    )
    doc.owner_id = recipient.user_id
    audit(db, actor, "document.transferred_from", previous.user_id, resource=doc.id)
    audit(db, actor, "document.transferred_to", recipient.user_id, resource=doc.id)


@router.get("/tenants", response_model=list[TenantInfo])
async def tenants(
    current: Superadmin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Tenant]:
    return list(await db.scalars(select(Tenant).order_by(Tenant.id).limit(limit).offset(offset)))


@router.patch("/tenants/{tenant_id}", response_model=TenantInfo)
async def change_tenant(
    tenant_id: UUID, data: ChangeTenant, current: Superadmin, db: SessionDep
) -> Tenant:
    if tenant_id == current.member.tenant_id and data.suspended:
        raise Forbidden
    tenant = await db.get(Tenant, tenant_id, with_for_update=True)
    if tenant is None:
        raise HTTPException(404)

    def record(action: str) -> None:
        # Keep the event in the affected organization's audit log.
        db.add(
            AuditEvent(
                tenant_id=tenant_id, actor_id=current.user.id, action=action, target_id=tenant_id
            )
        )

    if data.name is not None and data.name != tenant.name:
        tenant.name = data.name
        record("tenant.renamed")
    if data.suspended is not None and tenant.suspended != data.suspended:
        tenant.suspended = data.suspended
        if data.suspended:
            await db.execute(
                update(AuthSession)
                .where(AuthSession.tenant_id == tenant_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
            await db.execute(delete(Invitation).where(Invitation.tenant_id == tenant_id))
        record("tenant.suspended" if data.suspended else "tenant.resumed")
    return tenant
