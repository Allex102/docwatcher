from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base
from .documents import DocumentVersion


class VectorJob(Base):
    """Desired vector state per version. Cleanup must survive deletion of the original."""

    __tablename__ = "vector_jobs"
    __table_args__ = (Index("ix_vector_due", "bucket", "available_at"),)

    version_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    document_id: Mapped[UUID]
    bucket: Mapped[str]
    run_id: Mapped[UUID]
    cleanup: Mapped[bool]
    attempt: Mapped[int]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


async def enqueue(
    session: AsyncSession, version: DocumentVersion, bucket: str, *, cleanup: bool = False
) -> None:
    values = {
        "bucket": bucket,
        "run_id": uuid4(),
        "cleanup": cleanup,
        "attempt": 0,
        "available_at": func.now(),
    }
    statement = insert(VectorJob).values(
        version_id=version.id,
        document_id=version.document_id,
        tenant_id=version.tenant_id,
        **values,
    )
    await session.execute(
        statement.on_conflict_do_update(index_elements=["version_id"], set_=values)
    )
