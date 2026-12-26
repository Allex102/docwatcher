from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class IngestionEvent(Base):
    __tablename__ = "ingestion_outbox"

    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True
    )
    # Initial deliveries (including events from before the migration) have no run_id.
    run_id: Mapped[UUID | None]
    lease_id: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bucket: Mapped[str]
    attempt: Mapped[int] = mapped_column(server_default="1")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead: Mapped[bool] = mapped_column(server_default="false")


Index(
    "ix_ingestion_due",
    IngestionEvent.bucket,
    IngestionEvent.available_at,
    postgresql_where=IngestionEvent.published_at.is_(None),
)


Index(
    "ix_ingestion_published",
    IngestionEvent.bucket,
    IngestionEvent.published_at,
    postgresql_where=IngestionEvent.published_at.is_not(None) & IngestionEvent.dead.is_(False),
)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "version"],
            [
                "document_versions.tenant_id",
                "document_versions.document_id",
                "document_versions.version",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "document_id", "version", "chunk_index"),
        CheckConstraint("start_offset >= 0 AND end_offset > start_offset", name="chunk_offsets"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    document_id: Mapped[UUID]
    version: Mapped[int]
    chunk_index: Mapped[int]
    page_number: Mapped[int | None]
    start_offset: Mapped[int]
    end_offset: Mapped[int]
    content: Mapped[str]
    content_hash: Mapped[str]
    attributes: Mapped[dict[str, int | str]] = mapped_column("metadata", JSON)


# Keep the regconfig constant in the query so PostgreSQL can use the expression index.
CHUNK_TSVECTOR = func.to_tsvector(text("'russian'::regconfig"), DocumentChunk.content)
Index("ix_document_chunks_fts", CHUNK_TSVECTOR, postgresql_using="gin").ddl_if(dialect="postgresql")
