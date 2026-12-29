from uuid import UUID

from fastapi import APIRouter

from docwatcher.dependencies.admin import Grants
from docwatcher.schemas.acl import GrantInfo, Recipient
from docwatcher.schemas.mappers import present_list

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/documents/{document_id}/acl", tags=["document access"])


@router.get("")
async def permissions(
    document_id: UUID, cases: Grants, limit: Limit = 20, offset: Offset = 0
) -> list[GrantInfo]:
    return present_list(GrantInfo, await cases.permissions(document_id, limit, offset))


@router.put("/{kind}/{recipient_id}", status_code=204)
async def grant(document_id: UUID, kind: Recipient, recipient_id: UUID, cases: Grants) -> None:
    await cases.grant(document_id, kind, recipient_id)


@router.delete("/{kind}/{recipient_id}", status_code=204)
async def revoke(document_id: UUID, kind: Recipient, recipient_id: UUID, cases: Grants) -> None:
    await cases.revoke(document_id, kind, recipient_id)
