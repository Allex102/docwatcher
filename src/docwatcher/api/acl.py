from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from docwatcher.auth.access import audit
from docwatcher.database import SessionDep
from docwatcher.dependencies.auth import CurrentUser
from docwatcher.documents.repository import DocumentRepository
from docwatcher.exceptions import Forbidden
from docwatcher.models import DocumentGrant, Group, Membership, User
from docwatcher.schemas.acl import GrantInfo, Recipient

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/documents/{document_id}/acl", tags=["document access"])


@router.get("")
async def permissions(
    document_id: UUID, current: CurrentUser, db: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> list[GrantInfo]:
    member = current.member
    await DocumentRepository(db, member.tenant_id, member.user_id).get(document_id)
    grants = await db.scalars(
        select(DocumentGrant)
        .where(
            DocumentGrant.tenant_id == member.tenant_id, DocumentGrant.document_id == document_id
        )
        .order_by(DocumentGrant.created_at.desc(), DocumentGrant.id)
        .limit(limit)
        .offset(offset)
    )
    result = []
    for grant in grants:
        recipient = grant.user_id or grant.group_id
        assert recipient is not None  # one_grant_recipient constraint
        result.append(
            GrantInfo(
                kind="user" if grant.user_id else "group",
                recipient_id=recipient,
                created_at=grant.created_at,
            )
        )
    return result


@router.put("/{kind}/{recipient_id}", status_code=204)
async def grant(
    document_id: UUID, kind: Recipient, recipient_id: UUID, current: CurrentUser, db: SessionDep
) -> None:
    member = current.member
    if member.role == "viewer":
        raise Forbidden
    await DocumentRepository(db, member.tenant_id, member.user_id).get(document_id, lock=True)
    if kind == "user":
        if recipient_id == member.user_id:
            raise HTTPException(409)
        recipient = await db.scalar(
            select(Membership.user_id)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.tenant_id == member.tenant_id,
                Membership.user_id == recipient_id,
                Membership.blocked.is_(False),
                User.password_hash != "!",
            )
            .with_for_update(read=True)
        )
    else:
        recipient = await db.scalar(
            select(Group.id)
            .where(Group.tenant_id == member.tenant_id, Group.id == recipient_id)
            .with_for_update(read=True)
        )
    if recipient is None:
        raise HTTPException(404)
    created = await db.scalar(
        insert(DocumentGrant)
        .values(
            tenant_id=member.tenant_id,
            document_id=document_id,
            user_id=recipient_id if kind == "user" else None,
            group_id=recipient_id if kind == "group" else None,
        )
        .on_conflict_do_nothing()
        .returning(DocumentGrant.id)
    )
    if created:
        audit(db, member, f"document.granted.{kind}", recipient_id, resource=document_id)


@router.delete("/{kind}/{recipient_id}", status_code=204)
async def revoke(
    document_id: UUID, kind: Recipient, recipient_id: UUID, current: CurrentUser, db: SessionDep
) -> None:
    member = current.member
    await DocumentRepository(db, member.tenant_id, member.user_id).get(document_id, lock=True)
    field = DocumentGrant.user_id if kind == "user" else DocumentGrant.group_id
    removed = await db.scalar(
        delete(DocumentGrant)
        .where(
            DocumentGrant.tenant_id == member.tenant_id,
            DocumentGrant.document_id == document_id,
            field == recipient_id,
        )
        .returning(DocumentGrant.id)
    )
    if removed:
        audit(db, member, f"document.revoked.{kind}", recipient_id, resource=document_id)
