from typing import Any
from uuid import UUID

from sqlalchemy import JSON, ForeignKeyConstraint, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, Record


class EvaluationRun(Record, Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "owner_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="CASCADE",
        ),
        Index("ix_evaluation_history", "tenant_id", "owner_id", "created_at", "id"),
    )

    tenant_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    documents: Mapped[list[str]] = mapped_column(JSONB().with_variant(JSON(), "sqlite"))
    report: Mapped[dict[str, Any]] = mapped_column(JSON)
