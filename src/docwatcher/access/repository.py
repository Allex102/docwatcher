from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import DocumentGrant, Group, GroupMember, Membership, User

from .dto import Recipient, RecipientOption


class GroupRepository(Repository):
    async def get(self, tenant: UUID, group: UUID, *, lock: bool = False) -> Group | None:
        query = select(Group).where(Group.tenant_id == tenant, Group.id == group)
        return await self.db.scalar(query.with_for_update() if lock else query)

    async def create(self, tenant: UUID, name: str) -> Group | None:
        return await self.db.scalar(
            insert(Group)
            .values(tenant_id=tenant, name=name)
            .on_conflict_do_nothing(index_elements=[Group.tenant_id, Group.name])
            .returning(Group)
        )

    async def groups(self, tenant: UUID, limit: int, offset: int) -> list[Group]:
        return list(
            await self.db.scalars(
                select(Group)
                .where(Group.tenant_id == tenant)
                .order_by(Group.name)
                .limit(limit)
                .offset(offset)
            )
        )

    async def delete(self, group: Group) -> None:
        await self.db.delete(group)

    async def add_member(self, tenant: UUID, group: UUID, user: UUID) -> bool:
        added = await self.db.scalar(
            insert(GroupMember)
            .values(tenant_id=tenant, group_id=group, user_id=user)
            .on_conflict_do_nothing()
            .returning(GroupMember.user_id)
        )
        return added is not None

    async def remove_member(self, tenant: UUID, group: UUID, user: UUID) -> bool:
        removed = await self.db.scalar(
            delete(GroupMember)
            .where(
                GroupMember.tenant_id == tenant,
                GroupMember.group_id == group,
                GroupMember.user_id == user,
            )
            .returning(GroupMember.user_id)
        )
        return removed is not None


class GrantRepository(Repository):
    async def recipients(
        self, member: Membership, kind: Recipient, query: str, *, for_group: bool
    ) -> list[RecipientOption]:
        # Editors can share with known addresses without browsing the member directory.
        if kind == "user":
            stmt = (
                select(User.id, User.email)
                .join(Membership, Membership.user_id == User.id)
                .where(
                    Membership.tenant_id == member.tenant_id,
                    Membership.blocked.is_(False),
                    User.password_hash != "!",
                )
                .order_by(User.email)
            )
            if not for_group:
                stmt = stmt.where(User.id != member.user_id)
            elif member.role == "admin":
                stmt = stmt.where(Membership.role.in_(["editor", "viewer"]))
            if member.role == "editor":
                stmt = stmt.where(func.lower(User.email) == query.lower())
            else:
                stmt = stmt.where(User.email.icontains(query, autoescape=True))
        else:
            stmt = (
                select(Group.id, Group.name)
                .where(
                    Group.tenant_id == member.tenant_id,
                    Group.name.icontains(query, autoescape=True),
                )
                .order_by(Group.name)
            )
        rows = await self.db.execute(stmt.limit(20))
        return [RecipientOption(uid, label) for uid, label in rows.tuples()]

    async def grants(
        self, tenant: UUID, document: UUID, limit: int, offset: int
    ) -> list[tuple[DocumentGrant, str]]:
        query = (
            select(DocumentGrant, func.coalesce(User.email, Group.name))
            .outerjoin(User, User.id == DocumentGrant.user_id)
            .outerjoin(Group, Group.id == DocumentGrant.group_id)
            .where(DocumentGrant.tenant_id == tenant, DocumentGrant.document_id == document)
            .order_by(DocumentGrant.created_at.desc(), DocumentGrant.id)
            .limit(limit)
            .offset(offset)
        )
        return list((await self.db.execute(query)).tuples())

    async def lock_recipient(self, tenant: UUID, kind: Recipient, recipient: UUID) -> bool:
        if kind == "user":
            query = (
                select(Membership.user_id)
                .join(User, User.id == Membership.user_id)
                .where(
                    Membership.tenant_id == tenant,
                    Membership.user_id == recipient,
                    Membership.blocked.is_(False),
                    User.password_hash != "!",
                )
            )
        else:
            query = select(Group.id).where(Group.tenant_id == tenant, Group.id == recipient)
        return await self.db.scalar(query.with_for_update(read=True)) is not None

    async def grant(
        self, tenant: UUID, documents: list[UUID], kind: Recipient, recipient: UUID
    ) -> list[UUID]:
        values = [
            {
                "tenant_id": tenant,
                "document_id": doc,
                "user_id": recipient if kind == "user" else None,
                "group_id": recipient if kind == "group" else None,
            }
            for doc in documents
        ]
        stmt = (
            insert(DocumentGrant)
            .values(values)
            .on_conflict_do_nothing()
            .returning(DocumentGrant.document_id)
        )
        return list(await self.db.scalars(stmt))

    async def revoke(
        self, tenant: UUID, documents: list[UUID], kind: Recipient, recipient: UUID
    ) -> list[UUID]:
        field = DocumentGrant.user_id if kind == "user" else DocumentGrant.group_id
        stmt = (
            delete(DocumentGrant)
            .where(
                DocumentGrant.tenant_id == tenant,
                DocumentGrant.document_id.in_(documents),
                field == recipient,
            )
            .returning(DocumentGrant.document_id)
        )
        return list(await self.db.scalars(stmt))

    async def clear(self, tenant: UUID, document: UUID) -> None:
        await self.db.execute(
            delete(DocumentGrant).where(
                DocumentGrant.tenant_id == tenant, DocumentGrant.document_id == document
            )
        )
