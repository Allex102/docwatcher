from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from docwatcher.documents.enums import VersionStatus

from .base import Base, Record


class PendingUpload(Base):
    """Ключ объекта до фиксации версии или завершения очистки."""

    __tablename__ = "pending_uploads"

    bucket: Mapped[str] = mapped_column(primary_key=True)
    object_key: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cleaning: Mapped[bool] = mapped_column(server_default="false")


class Document(Record, Base):
    """Документы"""

    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "owner_id"], ["memberships.tenant_id", "memberships.user_id"]
        ),
        UniqueConstraint("tenant_id", "id"),
    )

    tenant_id: Mapped[UUID]
    owner_id: Mapped[UUID]
    title: Mapped[str]
    organization_read: Mapped[bool] = mapped_column(server_default="false")
    deleting: Mapped[bool] = mapped_column(server_default="false")
    delete_bucket: Mapped[str | None]
    delete_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index(
    "ix_documents_delete_due",
    Document.delete_bucket,
    Document.delete_retry_at,
    postgresql_where=Document.deleting.is_(True),
)


Index(
    "ix_documents_visible_owner",
    Document.tenant_id,
    Document.owner_id,
    Document.created_at.desc(),
    Document.id,
    postgresql_where=Document.deleting.is_(False),
)


class DocumentVersion(Record, Base):
    """Версии документов"""

    __tablename__ = "document_versions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "document_id"], ["documents.tenant_id", "documents.id"]),
        UniqueConstraint("tenant_id", "document_id", "version"),
        CheckConstraint("version > 0", name="positive_version"),
        CheckConstraint("size_bytes >= 0", name="nonnegative_size"),
    )

    tenant_id: Mapped[UUID]
    document_id: Mapped[UUID]
    version: Mapped[int]
    filename: Mapped[str]
    object_key: Mapped[str] = mapped_column(unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    content_hash: Mapped[str]
    chunk_count: Mapped[int] = mapped_column(server_default="0")
    error_code: Mapped[str | None]
    status: Mapped[VersionStatus] = mapped_column(
        Enum(
            VersionStatus,
            name="version_status",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        server_default=VersionStatus.UPLOADED,
    )
