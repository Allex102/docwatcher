from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import Document, GroupMember, Membership, Tenant, User

from .dto import DocumentInfo, Member


class MembershipRepository(Repository):
    async def create(self, tenant: UUID, user: UUID, role: str) -> Membership | None:
        return await self.db.scalar(
            insert(Membership)
            .values(tenant_id=tenant, user_id=user, role=role)
            .on_conflict_do_nothing()
            .returning(Membership)
        )

    async def active_tenant_member(self, tenant: UUID, user: UUID) -> Membership | None:
        # Suspension locks the tenant exclusively before revoking its sessions.
        return await self.db.scalar(
            select(Membership)
            .join(Tenant, Tenant.id == Membership.tenant_id)
            .where(
                Membership.tenant_id == tenant,
                Membership.user_id == user,
                Tenant.suspended.is_(False),
            )
            .with_for_update(read=True)
        )

    async def role(self, tenant: UUID, user: UUID) -> str | None:
        return await self.db.scalar(
            select(Membership.role).where(
                Membership.tenant_id == tenant, Membership.user_id == user
            )
        )

    async def lock(self, tenant: UUID, user: UUID, *, shared: bool = False) -> Membership | None:
        return await self.db.get(
            Membership, (tenant, user), with_for_update={"read": shared}, populate_existing=True
        )

    async def lock_owners(
        self, tenant: UUID, previous: UUID, recipient: UUID
    ) -> dict[UUID, Membership]:
        rows = await self.db.scalars(
            select(Membership)
            .where(Membership.tenant_id == tenant, Membership.user_id.in_([previous, recipient]))
            .order_by(Membership.user_id)
            .with_for_update(read=True)
        )
        return {member.user_id: member for member in rows}

    async def members(
        self, tenant: UUID, limit: int, offset: int, *, group_id: UUID | None = None
    ) -> list[Member]:
        query = (
            select(Membership.user_id, Membership.role, Membership.blocked, User.email)
            .join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == tenant)
        )
        if group_id is not None:
            query = query.join(
                GroupMember,
                (GroupMember.user_id == Membership.user_id)
                & (GroupMember.tenant_id == Membership.tenant_id),
            ).where(GroupMember.group_id == group_id)
        rows = await self.db.execute(query.order_by(User.email).limit(limit).offset(offset))
        return [Member(*row) for row in rows.tuples()]


class TenantRepository(Repository):
    async def create(self, name: str) -> UUID:
        tenant = Tenant(id=uuid4(), name=name)
        self.db.add(tenant)
        await self.db.flush()
        return tenant.id

    async def tenants(self, limit: int, offset: int) -> list[Tenant]:
        return list(
            await self.db.scalars(select(Tenant).order_by(Tenant.id).limit(limit).offset(offset))
        )

    async def lock_for_change(self, home: UUID, target: UUID, operator: UUID) -> Tenant | None:
        # Acquire both rows in the same order for A -> B and B -> A. A self-rename
        # takes a single write lock, never an upgrade from FOR SHARE.
        eligible = select(User.id).where(User.id == operator, User.is_superadmin.is_(True))
        rows = await self.db.scalars(
            select(Tenant)
            .where(Tenant.id.in_({home, target}), eligible.exists())
            .order_by(Tenant.id)
            .with_for_update()
        )
        return next((tenant for tenant in rows if tenant.id == target), None)

    async def documents(self, tenant: UUID, limit: int, offset: int) -> list[DocumentInfo]:
        rows = await self.db.execute(
            select(Document.id, Document.owner_id, Document.title, Document.created_at)
            .where(Document.tenant_id == tenant, Document.deleting.is_(False))
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
        return [DocumentInfo(*row) for row in rows.tuples()]

    async def lock_document(self, tenant: UUID, document: UUID) -> Document | None:
        return await self.db.scalar(
            select(Document)
            .where(
                Document.id == document, Document.tenant_id == tenant, Document.deleting.is_(False)
            )
            .with_for_update()
        )
