from typing import Any
from uuid import UUID

from sqlalchemy import JSON, ForeignKeyConstraint, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, Record


class ChatTurn(Record, Base):
    __tablename__ = "chat_turns"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "owner_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="CASCADE",
        ),
        Index("ix_chat_history", "tenant_id", "owner_id", "created_at", "id"),
    )

    tenant_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    question: Mapped[str]
    reply_to: Mapped[UUID | None]
    # Include every document shown to the model, even if it wasn't cited.
    documents: Mapped[list[str]] = mapped_column(JSONB().with_variant(JSON(), "sqlite"))
    response: Mapped[dict[str, Any]] = mapped_column(JSON)
