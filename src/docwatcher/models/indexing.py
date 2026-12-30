from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Index
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class VectorCollection(Base):
    """Keep retired destinations discoverable even after the last document is removed."""

    __tablename__ = "vector_collections"
    collection: Mapped[str] = mapped_column(primary_key=True)
    model: Mapped[str]


class VectorJob(Base):
    """A null due date retains the destination without scheduling work."""

    __tablename__ = "vector_jobs"
    __table_args__ = (Index("ix_vector_due", "bucket", "available_at"),)

    version_id: Mapped[UUID] = mapped_column(primary_key=True)
    collection: Mapped[str] = mapped_column(primary_key=True)
    model: Mapped[str]
    tenant_id: Mapped[UUID]
    document_id: Mapped[UUID]
    bucket: Mapped[str]
    run_id: Mapped[UUID]
    cleanup: Mapped[bool]
    attempt: Mapped[int]
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
