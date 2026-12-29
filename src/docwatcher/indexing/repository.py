from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from docwatcher.config import Settings
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import DocumentVersion, VectorJob


def lock_key(version_id: UUID) -> int:
    return int.from_bytes(version_id.bytes[:8], signed=True)


class VectorJobRepository(Repository):
    async def try_lock(self, version_id: UUID) -> bool:
        return bool(
            await self.db.scalar(select(func.pg_try_advisory_xact_lock(lock_key(version_id))))
        )

    async def suspend(self, version_id: UUID) -> None:
        await self.db.execute(
            update(VectorJob)
            .where(VectorJob.version_id == version_id, VectorJob.cleanup.is_(False))
            .values(available_at=None)
        )

    async def retire(self, version_id: UUID, *, keep: str | None = None) -> None:
        """Schedule each previously registered destination, including partial writes."""
        stmt = update(VectorJob).where(VectorJob.version_id == version_id)
        if keep is not None:
            stmt = stmt.where(VectorJob.collection != keep)
        await self.db.execute(
            stmt.values(cleanup=True, run_id=uuid4(), attempt=0, available_at=func.now())
        )

    async def enqueue(self, version: DocumentVersion, bucket: str, settings: Settings) -> None:
        await self.suspend(version.id)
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
        await self.db.execute(
            statement.on_conflict_do_update(
                index_elements=["version_id", "collection"], set_=values
            )
        )
