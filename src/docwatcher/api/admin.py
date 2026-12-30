from uuid import UUID

from fastapi import APIRouter

from docwatcher.dependencies.admin import Admin, Platform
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
from docwatcher.schemas.mappers import present, present_list

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], max_body_size=16384)


@router.post("/invitations", status_code=201)
async def invite(data: Invite, cases: Admin) -> InvitationToken:
    return present(InvitationToken, await cases.invite(data.email, data.role))


@router.get("/invitations", response_model=list[InvitationInfo])
async def invitations(cases: Admin, limit: Limit = 20, offset: Offset = 0) -> list[InvitationInfo]:
    return present_list(InvitationInfo, await cases.invitations(limit, offset))


@router.delete("/invitations/{invitation_id}", status_code=204)
async def cancel(invitation_id: UUID, cases: Admin) -> None:
    await cases.cancel(invitation_id)


@router.get("/members")
async def members(cases: Admin, limit: Limit = 20, offset: Offset = 0) -> list[Member]:
    return present_list(Member, await cases.members(limit, offset))


@router.patch("/members/{user_id}", status_code=204)
async def edit_member(user_id: UUID, data: ChangeMember, cases: Admin) -> None:
    await cases.edit_member(user_id, data.role, data.blocked)


@router.delete("/members/{user_id}/sessions", status_code=204)
async def revoke_sessions(user_id: UUID, cases: Admin) -> None:
    await cases.revoke_sessions(user_id)


@router.get("/audit", response_model=list[Event])
async def audit_events(cases: Admin, limit: Limit = 20, offset: Offset = 0) -> list[Event]:
    return present_list(Event, await cases.audit_events(limit, offset))


@router.get("/documents", response_model=list[DocumentInfo])
async def documents(cases: Admin, limit: Limit = 20, offset: Offset = 0) -> list[DocumentInfo]:
    return present_list(DocumentInfo, await cases.documents(limit, offset))


@router.post("/documents/{document_id}/transfer", status_code=204)
async def transfer_document(document_id: UUID, data: TransferDocument, cases: Admin) -> None:
    await cases.transfer_document(document_id, data.previous_owner_id, data.owner_id)


@router.get("/tenants", response_model=list[TenantInfo])
async def tenants(cases: Platform, limit: Limit = 20, offset: Offset = 0) -> list[TenantInfo]:
    return present_list(TenantInfo, await cases.tenants(limit, offset))


@router.patch("/tenants/{tenant_id}", response_model=TenantInfo)
async def change_tenant(tenant_id: UUID, data: ChangeTenant, cases: Platform) -> TenantInfo:
    return present(TenantInfo, await cases.change_tenant(tenant_id, data.name, data.suspended))
