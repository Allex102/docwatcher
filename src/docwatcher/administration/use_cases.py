from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from docwatcher.audit.repository import Event
from docwatcher.auth.access import AccessService, Authorized, can_manage
from docwatcher.auth.security import digest
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.auth import Conflict, NotFound
from docwatcher.models import Invitation, Tenant

from .dto import DocumentInfo, InvitationInfo, InvitationToken, Member, TenantInfo


@dataclass(frozen=True)
class AdminUseCases:
    access: Authorized

    async def invite(self, email: str, role: str) -> InvitationToken:
        async with self.access.admin() as (tx, actor):
            if not can_manage(actor.role, role):
                raise Forbidden
            token = token_urlsafe(32)
            invitation = Invitation(
                id=uuid4(),
                issuer_id=actor.user_id,
                tenant_id=actor.tenant_id,
                email=email.lower(),
                role=role,
                digest=digest(token),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
            tx.invitations.add(invitation)
            tx.audit.by(actor, f"invitation.created.{role}", invitation.id)
            return InvitationToken(invitation.id, token, invitation.expires_at)

    async def invitations(self, limit: int, offset: int) -> list[InvitationInfo]:
        async with self.access.admin() as (tx, actor):
            issuer = None if actor.role == "owner" else actor.user_id
            pending = await tx.invitations.pending(actor.tenant_id, issuer, limit, offset)
            return [
                InvitationInfo(i.id, i.email, i.role, i.issuer_id, i.expires_at) for i in pending
            ]

    async def cancel(self, invitation_id: UUID) -> None:
        async with self.access.admin() as (tx, actor):
            issuer = None if actor.role == "owner" else actor.user_id
            if not await tx.invitations.cancel(actor.tenant_id, issuer, invitation_id):
                raise NotFound
            tx.audit.by(actor, "invitation.revoked", invitation_id)

    async def members(self, limit: int, offset: int) -> list[Member]:
        async with self.access.admin() as (tx, actor):
            return await tx.members.members(actor.tenant_id, limit, offset)

    async def edit_member(self, user_id: UUID, role: str | None, blocked: bool | None) -> None:
        async with self.access.admin() as (tx, actor):
            if role and not can_manage(actor.role, role):
                raise Forbidden
            service = AccessService(tx)
            member = await service.managed_member(actor, user_id)
            role_changed = role is not None and member.role != role
            blocking = blocked is True and not member.blocked
            if role and role_changed:
                member.role = role
                tx.audit.by(actor, f"member.role.{role}", user_id)
            if blocked is not None and blocked != member.blocked:
                member.blocked = blocked
                tx.audit.by(actor, "member.blocked" if blocked else "member.unblocked", user_id)
            if blocking or role_changed:
                await service.revoke_access(actor.tenant_id, user_id)

    async def revoke_sessions(self, user_id: UUID) -> None:
        async with self.access.admin() as (tx, actor):
            await AccessService(tx).managed_member(actor, user_id)
            await tx.sessions.revoke(actor.tenant_id, user_id)
            tx.audit.by(actor, "member.sessions_revoked", user_id)

    async def audit_events(self, limit: int, offset: int) -> list[Event]:
        async with self.access.admin() as (tx, actor):
            return await tx.audit.events(actor.tenant_id, limit, offset)

    async def documents(self, limit: int, offset: int) -> list[DocumentInfo]:
        async with self.access.admin() as (tx, actor):
            return await tx.tenants.documents(actor.tenant_id, limit, offset)

    async def transfer_document(
        self, document_id: UUID, previous_owner_id: UUID, owner_id: UUID
    ) -> None:
        async with self.access.admin() as (tx, actor):
            if owner_id in {actor.user_id, previous_owner_id}:
                raise Forbidden
            # Lock both members in stable order before the document, as document writers do.
            owners = await tx.members.lock_owners(actor.tenant_id, previous_owner_id, owner_id)
            previous = owners.get(previous_owner_id)
            recipient = owners.get(owner_id)
            if previous is None or recipient is None:
                raise NotFound
            if (
                not can_manage(actor.role, previous.role)
                or not can_manage(actor.role, recipient.role)
                or recipient.role == "viewer"
                or recipient.blocked
                or await tx.users.is_fixture(owner_id)
            ):
                raise Forbidden
            if not previous.blocked:
                raise Conflict
            doc = await tx.tenants.lock_document(actor.tenant_id, document_id)
            if doc is None:
                raise NotFound
            if doc.owner_id != previous.user_id:
                raise Conflict
            # The new owner controls visibility for all versions.
            await tx.grants.clear(actor.tenant_id, document_id)
            doc.owner_id = recipient.user_id
            tx.audit.by(actor, "document.transferred_from", previous.user_id, resource=doc.id)
            tx.audit.by(actor, "document.transferred_to", recipient.user_id, resource=doc.id)


def tenant_info(tenant: Tenant) -> TenantInfo:
    return TenantInfo(tenant.id, tenant.name, tenant.suspended, tenant.created_at)


@dataclass(frozen=True)
class PlatformUseCases:
    access: Authorized

    async def tenants(self, limit: int, offset: int) -> list[TenantInfo]:
        async with self.access.platform() as (tx, _):
            return [tenant_info(t) for t in await tx.tenants.tenants(limit, offset)]

    async def change_tenant(
        self, tenant_id: UUID, name: str | None, suspended: bool | None
    ) -> TenantInfo:
        async with self.access.platform() as (tx, actor):
            if tenant_id == actor.tenant_id and suspended:
                raise Forbidden
            tenant = await tx.tenants.lock(tenant_id)
            if tenant is None:
                raise NotFound
            if name is not None and name != tenant.name:
                tenant.name = name
                tx.audit.record(tenant_id, actor.user_id, "tenant.renamed", tenant_id)
            if suspended is not None and tenant.suspended != suspended:
                tenant.suspended = suspended
                if suspended:
                    await AccessService(tx).revoke_access(tenant_id)
                action = "tenant.suspended" if suspended else "tenant.resumed"
                tx.audit.record(tenant_id, actor.user_id, action, tenant_id)
            return tenant_info(tenant)
