from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from docwatcher.config import Settings

from .base import Base
from .documents import DocumentVersion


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


def lock_key(version_id: UUID) -> int:
    return int.from_bytes(version_id.bytes[:8], signed=True)


async def suspend(session: AsyncSession, version_id: UUID) -> None:
    await session.execute(
        update(VectorJob)
        .where(VectorJob.version_id == version_id, VectorJob.cleanup.is_(False))
        .values(available_at=None)
    )


async def retire(session: AsyncSession, version_id: UUID, *, keep: str | None = None) -> None:
    """Schedule each previously registered destination, including partial writes."""
    stmt = update(VectorJob).where(VectorJob.version_id == version_id)
    if keep is not None:
        stmt = stmt.where(VectorJob.collection != keep)
    await session.execute(
        stmt.values(cleanup=True, run_id=uuid4(), attempt=0, available_at=func.now())
    )


async def enqueue(
    session: AsyncSession, version: DocumentVersion, bucket: str, settings: Settings
) -> None:
    await suspend(session, version.id)
    values = {
        "bucket": bucket,
        "run_id": uuid4(),
        "model": settings.model_version,
        "cleanup": False,
        "attempt": 0,
        "available_at": func.now(),
    }
    statement = insert(VectorJob).values(
        version_id=version.id,
        collection=settings.qdrant_collection,
        document_id=version.document_id,
        tenant_id=version.tenant_id,
        **values,
    )
    await session.execute(
        statement.on_conflict_do_update(index_elements=["version_id", "collection"], set_=values)
    )
