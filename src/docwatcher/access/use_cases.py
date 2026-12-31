from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from docwatcher.administration.dto import Member
from docwatcher.auth.access import Authorized, can_manage
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.auth import Conflict, NotFound
from docwatcher.infrastructure.unit_of_work import Repositories
from docwatcher.models import DocumentGrant, Group, Membership

from .dto import GrantInfo, GroupInfo, Recipient, RecipientOption


def group_info(group: Group) -> GroupInfo:
    return GroupInfo(group.id, group.name, group.created_at)


def grant_info(grant: DocumentGrant, label: str) -> GrantInfo:
    recipient = grant.user_id or grant.group_id
    assert recipient is not None  # one_grant_recipient constraint
    return GrantInfo("user" if grant.user_id else "group", recipient, grant.created_at, label)


async def group_target(tx: Repositories, actor: Membership, user_id: UUID) -> Membership:
    target = await tx.members.lock(actor.tenant_id, user_id, shared=True)
    if target is None:
        raise NotFound
    if actor.role != "owner" and not can_manage(actor.role, target.role):
        raise Forbidden
    return target


@dataclass(frozen=True)
class GroupUseCases:
    access: Authorized

    async def create_group(self, name: str) -> GroupInfo:
        async with self.access.admin() as (tx, actor):
            group = await tx.groups.create(actor.tenant_id, name)
            if group is None:
                raise Conflict
            tx.audit.by(actor, "group.created", group.id)
            return group_info(group)

    async def groups(self, limit: int, offset: int) -> list[GroupInfo]:
        async with self.access.admin() as (tx, actor):
            return [group_info(g) for g in await tx.groups.groups(actor.tenant_id, limit, offset)]

    async def delete_group(self, group_id: UUID) -> None:
        async with self.access.admin() as (tx, actor):
            if actor.role != "owner":
                raise Forbidden
            group = await tx.groups.get(actor.tenant_id, group_id, lock=True)
            if group is None:
                raise NotFound
            await tx.groups.delete(group)
            tx.audit.by(actor, "group.deleted", group_id)

    async def members(self, group_id: UUID, limit: int, offset: int) -> list[Member]:
        async with self.access.admin() as (tx, actor):
            if await tx.groups.get(actor.tenant_id, group_id) is None:
                raise NotFound
            return await tx.members.members(actor.tenant_id, limit, offset, group_id=group_id)

    async def add_member(self, group_id: UUID, user_id: UUID) -> None:
        async with self.access.admin() as (tx, actor):
            target = await group_target(tx, actor, user_id)
            if target.blocked or await tx.users.is_fixture(user_id):
                raise Forbidden
            if await tx.groups.get(actor.tenant_id, group_id, lock=True) is None:
                raise NotFound
            if await tx.groups.add_member(actor.tenant_id, group_id, user_id):
                tx.audit.by(actor, "group.member_added", user_id, resource=group_id)

    async def remove_member(self, group_id: UUID, user_id: UUID) -> None:
        async with self.access.admin() as (tx, actor):
            await group_target(tx, actor, user_id)
            if await tx.groups.get(actor.tenant_id, group_id, lock=True) is None:
                raise NotFound
            if await tx.groups.remove_member(actor.tenant_id, group_id, user_id):
                tx.audit.by(actor, "group.member_removed", user_id, resource=group_id)


@dataclass(frozen=True)
class GrantUseCases:
    access: Authorized

    async def permissions(self, document_id: UUID, limit: int, offset: int) -> list[GrantInfo]:
        async with self.access.account() as (tx, current):
            await tx.documents(current.member).get(document_id)
            rows = await tx.grants.grants(current.member.tenant_id, document_id, limit, offset)
            return [grant_info(*row) for row in rows]

    async def recipients(
        self, kind: Recipient, query: str, *, for_group: bool
    ) -> list[RecipientOption]:
        async with self.access.account() as (tx, current):
            member = current.member
            if member.role == "viewer" or (
                for_group and (member.role == "editor" or kind != "user")
            ):
                raise Forbidden
            return await tx.grants.recipients(member, kind, query.strip(), for_group=for_group)

    async def owned_ids(
        self, folder_id: UUID | None, favorites: bool, title: str | None
    ) -> list[UUID]:
        async with self.access.account() as (tx, current):
            if current.member.role == "viewer":
                raise Forbidden
            return await tx.documents(current.member).owned_ids(folder_id, favorites, title)

    async def change(
        self,
        ids: list[UUID],
        kind: Recipient | Literal["organization"],
        recipient: UUID | None,
        *,
        enabled: bool,
    ) -> None:
        async with self.access.account() as (tx, current):
            member = current.member
            if enabled and member.role == "viewer":
                raise Forbidden
            docs = await tx.documents(member).lock_owned(ids)
            tenant = member.tenant_id
            if kind == "organization":
                changed = []
                for doc in docs:
                    if doc.organization_read != enabled:
                        doc.organization_read = enabled
                        changed.append(doc.id)
            else:
                assert recipient is not None
                if enabled:
                    if kind == "user" and recipient == member.user_id:
                        raise Conflict
                    if not await tx.grants.lock_recipient(tenant, kind, recipient):
                        raise NotFound
                    changed = await tx.grants.grant(tenant, ids, kind, recipient)
                else:
                    changed = await tx.grants.revoke(tenant, ids, kind, recipient)
            action = "granted" if enabled else "revoked"
            for document in changed:
                tx.audit.by(member, f"document.{action}.{kind}", recipient, resource=document)
