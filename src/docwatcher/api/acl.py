from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from docwatcher.dependencies.admin import Grants
from docwatcher.schemas.acl import (
    AccessChange,
    GrantInfo,
    Recipient,
    RecipientOption,
    RecipientSearch,
)
from docwatcher.schemas.mappers import present_list

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/documents", max_body_size=32768, tags=["document access"])


@router.get("/{document_id}/acl")
async def permissions(
    document_id: UUID, cases: Grants, limit: Limit = 20, offset: Offset = 0
) -> list[GrantInfo]:
    return present_list(GrantInfo, await cases.permissions(document_id, limit, offset))


@router.put("/{document_id}/acl/{kind}/{recipient_id}", status_code=204)
async def grant(document_id: UUID, kind: Recipient, recipient_id: UUID, cases: Grants) -> None:
    await cases.change([document_id], kind, recipient_id, enabled=True)


@router.delete("/{document_id}/acl/{kind}/{recipient_id}", status_code=204)
async def revoke(document_id: UUID, kind: Recipient, recipient_id: UUID, cases: Grants) -> None:
    await cases.change([document_id], kind, recipient_id, enabled=False)


@router.put("/access", status_code=204, summary="Изменить доступ к выбранным документам")
async def change_access(data: AccessChange, cases: Grants) -> None:
    await cases.change(data.document_ids, data.kind, data.recipient_id, enabled=data.enabled)


@router.post("/access/recipients", summary="Найти получателя доступа")
async def recipients(data: RecipientSearch, cases: Grants) -> list[RecipientOption]:
    return present_list(
        RecipientOption, await cases.recipients(data.kind, data.query, for_group=data.for_group)
    )


@router.get("/access/owned", summary="Свои документы по фильтру (до 501 ID)")
async def owned_ids(
    cases: Grants,
    folder_id: UUID | None = None,
    favorites: bool = False,
    title: Annotated[str | None, Query(max_length=255, pattern=r"^[^\x00]+$")] = None,
) -> list[UUID]:
    return await cases.owned_ids(folder_id, favorites, title)
