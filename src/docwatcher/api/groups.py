from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.auth.access import audit, can_manage
from docwatcher.database import SessionDep
from docwatcher.dependencies.auth import Admin
from docwatcher.exceptions import Forbidden
from docwatcher.models import Group, GroupMember, Membership, User
from docwatcher.schemas.acl import GroupInfo, GroupName
from docwatcher.schemas.auth import Member

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/admin/groups", tags=["groups"], max_body_size=16384)


async def get_group(
    db: SessionDep, actor: Membership, group_id: UUID, *, lock: bool = False
) -> Group:
    query = select(Group).where(Group.tenant_id == actor.tenant_id, Group.id == group_id)
    group = await db.scalar(query.with_for_update() if lock else query)
    if group is None:
        raise HTTPException(404)
    return group


@router.post("", response_model=GroupInfo, status_code=201)
async def create_group(data: GroupName, actor: Admin, db: SessionDep) -> Group:
    group = await db.scalar(
        insert(Group)
        .values(tenant_id=actor.tenant_id, name=data.name)
        .on_conflict_do_nothing(index_elements=[Group.tenant_id, Group.name])
        .returning(Group)
    )
    if group is None:
        raise HTTPException(409)
    audit(db, actor, "group.created", group.id)
    return group


@router.get("", response_model=list[GroupInfo])
async def groups(
    actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Group]:
    return list(
        await db.scalars(
            select(Group)
            .where(Group.tenant_id == actor.tenant_id)
            .order_by(Group.name)
            .limit(limit)
            .offset(offset)
        )
    )


@router.delete("/{group_id}", status_code=204)
async def delete_group(group_id: UUID, actor: Admin, db: SessionDep) -> None:
    if actor.role != "owner":
        raise Forbidden
    group = await get_group(db, actor, group_id, lock=True)
    await db.delete(group)
    audit(db, actor, "group.deleted", group_id)


@router.get("/{group_id}/members")
async def members(
    group_id: UUID, actor: Admin, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[Member]:
    await get_group(db, actor, group_id)
    rows = await db.execute(
        select(Membership.user_id, Membership.role, Membership.blocked, User.email)
        .join(User, User.id == Membership.user_id)
        .join(
            GroupMember,
            (GroupMember.user_id == Membership.user_id)
            & (GroupMember.tenant_id == Membership.tenant_id),
        )
        .where(Membership.tenant_id == actor.tenant_id, GroupMember.group_id == group_id)
        .order_by(User.email)
        .limit(limit)
        .offset(offset)
    )
    return [Member.model_validate(row._mapping) for row in rows]


async def group_target(db: SessionDep, actor: Membership, user_id: UUID) -> Membership:
    target = await db.get(Membership, (actor.tenant_id, user_id), with_for_update={"read": True})
    if target is None:
        raise HTTPException(404)
    if actor.role != "owner" and not can_manage(actor.role, target.role):
        raise Forbidden
    return target


@router.put("/{group_id}/members/{user_id}", status_code=204)
async def add_member(group_id: UUID, user_id: UUID, actor: Admin, db: SessionDep) -> None:
    target = await group_target(db, actor, user_id)
    if (
        target.blocked
        or await db.scalar(select(User.password_hash).where(User.id == user_id)) == "!"
    ):
        raise Forbidden
    await get_group(db, actor, group_id, lock=True)
    added = await db.scalar(
        insert(GroupMember)
        .values(tenant_id=actor.tenant_id, group_id=group_id, user_id=user_id)
        .on_conflict_do_nothing()
        .returning(GroupMember.user_id)
    )
    if added:
        audit(db, actor, "group.member_added", user_id, resource=group_id)


@router.delete("/{group_id}/members/{user_id}", status_code=204)
async def remove_member(group_id: UUID, user_id: UUID, actor: Admin, db: SessionDep) -> None:
    await group_target(db, actor, user_id)
    await get_group(db, actor, group_id, lock=True)
    removed = await db.scalar(
        delete(GroupMember)
        .where(
            GroupMember.tenant_id == actor.tenant_id,
            GroupMember.group_id == group_id,
            GroupMember.user_id == user_id,
        )
        .returning(GroupMember.user_id)
    )
    if removed:
        audit(db, actor, "group.member_removed", user_id, resource=group_id)
