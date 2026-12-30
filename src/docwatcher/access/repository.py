from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import DocumentGrant, Group, GroupMember, Membership, User

from .dto import Recipient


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
    async def grants(
        self, tenant: UUID, document: UUID, limit: int, offset: int
    ) -> list[DocumentGrant]:
        return list(
            await self.db.scalars(
                select(DocumentGrant)
                .where(DocumentGrant.tenant_id == tenant, DocumentGrant.document_id == document)
                .order_by(DocumentGrant.created_at.desc(), DocumentGrant.id)
                .limit(limit)
                .offset(offset)
            )
        )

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

    async def grant(self, tenant: UUID, document: UUID, kind: Recipient, recipient: UUID) -> bool:
        created = await self.db.scalar(
            insert(DocumentGrant)
            .values(
                tenant_id=tenant,
                document_id=document,
                user_id=recipient if kind == "user" else None,
                group_id=recipient if kind == "group" else None,
            )
            .on_conflict_do_nothing()
            .returning(DocumentGrant.id)
        )
        return created is not None

    async def revoke(self, tenant: UUID, document: UUID, kind: Recipient, recipient: UUID) -> bool:
        field = DocumentGrant.user_id if kind == "user" else DocumentGrant.group_id
        removed = await self.db.scalar(
            delete(DocumentGrant)
            .where(
                DocumentGrant.tenant_id == tenant,
                DocumentGrant.document_id == document,
                field == recipient,
            )
            .returning(DocumentGrant.id)
        )
        return removed is not None

    async def clear(self, tenant: UUID, document: UUID) -> None:
        await self.db.execute(
            delete(DocumentGrant).where(
                DocumentGrant.tenant_id == tenant, DocumentGrant.document_id == document
            )
        )
