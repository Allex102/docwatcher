from uuid import UUID

from fastapi import APIRouter

from docwatcher.dependencies.admin import Groups
from docwatcher.schemas.acl import GroupInfo, GroupName
from docwatcher.schemas.auth import Member
from docwatcher.schemas.mappers import present, present_list

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/admin/groups", tags=["groups"], max_body_size=16384)


@router.post("", response_model=GroupInfo, status_code=201)
async def create_group(data: GroupName, cases: Groups) -> GroupInfo:
    return present(GroupInfo, await cases.create_group(data.name))


@router.get("", response_model=list[GroupInfo])
async def groups(cases: Groups, limit: Limit = 20, offset: Offset = 0) -> list[GroupInfo]:
    return present_list(GroupInfo, await cases.groups(limit, offset))


@router.delete("/{group_id}", status_code=204)
async def delete_group(group_id: UUID, cases: Groups) -> None:
    await cases.delete_group(group_id)


@router.get("/{group_id}/members")
async def members(
    group_id: UUID, cases: Groups, limit: Limit = 20, offset: Offset = 0
) -> list[Member]:
    return present_list(Member, await cases.members(group_id, limit, offset))


@router.put("/{group_id}/members/{user_id}", status_code=204)
async def add_member(group_id: UUID, user_id: UUID, cases: Groups) -> None:
    await cases.add_member(group_id, user_id)


@router.delete("/{group_id}/members/{user_id}", status_code=204)
async def remove_member(group_id: UUID, user_id: UUID, cases: Groups) -> None:
    await cases.remove_member(group_id, user_id)
