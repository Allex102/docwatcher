from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, Record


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
    deleting: Mapped[bool] = mapped_column(server_default="false")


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
    status: Mapped[str] = mapped_column(server_default="uploaded")
