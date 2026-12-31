from uuid import UUID

from sqlalchemy import ColumnElement, Uuid, and_, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute

from docwatcher.models import Document, DocumentGrant, GroupMember


def readable(tenant: UUID, user: UUID) -> ColumnElement[bool]:
    """The same PostgreSQL scope for originals, RAG, agent tools and history."""
    groups = select(GroupMember.group_id).where(
        GroupMember.tenant_id == tenant, GroupMember.user_id == user
    )
    shared = select(DocumentGrant.document_id).where(
        DocumentGrant.tenant_id == tenant,
        or_(DocumentGrant.user_id == user, DocumentGrant.group_id.in_(groups)),
    )
    return and_(
        Document.tenant_id == tenant,
        Document.deleting.is_(False),
        or_(
            Document.owner_id == user, Document.organization_read.is_(True), Document.id.in_(shared)
        ),
    )


def visible_context(
    tenant: UUID, user: UUID, documents: InstrumentedAttribute[list[str]]
) -> ColumnElement[bool]:
    # Apply before pagination. Hide the entire turn or report if any
    # of its documents is no longer readable, including uncited sources.
    sources = func.jsonb_array_elements_text(documents).table_valued("value")
    allowed = select(Document.id).where(
        Document.id == sources.c.value.cast(Uuid), readable(tenant, user)
    )
    missing = select(1).select_from(sources).where(~allowed.exists())
    return ~missing.exists()
