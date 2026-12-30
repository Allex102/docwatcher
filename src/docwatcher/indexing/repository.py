from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import Document, DocumentChunk, DocumentVersion, VectorCollection, VectorJob


def lock_key(version_id: UUID) -> int:
    return int.from_bytes(version_id.bytes[:8], signed=True)


class VectorJobRepository(Repository):
    async def due(self, bucket: str, collection: str) -> list[tuple[UUID, str]]:
        rows = await self.db.execute(
            select(VectorJob.version_id, VectorJob.collection)
            .where(
                VectorJob.bucket == bucket,
                VectorJob.available_at <= func.now(),
                or_(VectorJob.cleanup.is_(True), VectorJob.collection == collection),
            )
            .order_by(VectorJob.available_at, VectorJob.version_id, VectorJob.collection)
            .limit(32)
        )
        return list(rows.tuples())

    async def acquire_worker_lock(self, version_id: UUID) -> bool:
        return bool(await self.db.scalar(select(func.pg_try_advisory_lock(lock_key(version_id)))))

    async def release_worker_lock(self, version_id: UUID) -> None:
        await self.db.execute(select(func.pg_advisory_unlock(lock_key(version_id))))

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

    async def claim(self, version_id: UUID, collection: str, bucket: str) -> VectorJob | None:
        job = await self.db.scalar(
            select(VectorJob).where(
                VectorJob.version_id == version_id,
                VectorJob.collection == collection,
                VectorJob.bucket == bucket,
                VectorJob.available_at <= func.now(),
            )
        )
        if not job or job.cleanup:
            return job
        doc = await self.db.get(Document, job.document_id, with_for_update=True)
        version = await self.db.get(DocumentVersion, version_id, with_for_update=True)
        if not doc or doc.deleting or not version or version.tenant_id != job.tenant_id:
            return None
        # The document lock may have waited for a reindex. Read the run again.
        if version.status not in (VersionStatus.CHUNKED, VersionStatus.EMBEDDING):
            return None
        if not await self.current(job):
            return None
        job.run_id = uuid4()
        version.status = VersionStatus.EMBEDDING
        version.error_code = None
        return job

    async def current(self, job: VectorJob, *, lock: bool = False) -> VectorJob | None:
        query = select(VectorJob).where(
            VectorJob.version_id == job.version_id,
            VectorJob.collection == job.collection,
            VectorJob.bucket == job.bucket,
            VectorJob.run_id == job.run_id,
            VectorJob.available_at.is_not(None),
        )
        return await self.db.scalar(query.with_for_update() if lock else query)

    async def register_collection(self, job: VectorJob) -> str | None:
        await self.db.execute(
            insert(VectorCollection)
            .values(collection=job.collection, model=job.model)
            .on_conflict_do_nothing()
        )
        return await self.db.scalar(
            select(VectorCollection.model).where(VectorCollection.collection == job.collection)
        )

    async def chunk_batch(
        self, job: VectorJob, offset: int, limit: int
    ) -> list[DocumentChunk] | None:
        version = await self.db.get(DocumentVersion, job.version_id)
        if version is None:
            return None
        if offset == version.chunk_count:
            return []
        chunks = list(
            await self.db.scalars(
                select(DocumentChunk)
                .where(
                    DocumentChunk.tenant_id == job.tenant_id,
                    DocumentChunk.document_id == job.document_id,
                    DocumentChunk.version == version.version,
                    DocumentChunk.chunk_index >= offset,
                )
                .order_by(DocumentChunk.chunk_index)
                .limit(limit)
            )
        )
        if not chunks or chunks[-1].chunk_index != offset + len(chunks) - 1:
            raise ValueError("Missing chunk")
        return chunks

    async def finish(self, job: VectorJob, error: str | None, retry: timedelta | None) -> bool:
        current = await self.current(job, lock=True)
        if current is None:
            return False
        if job.cleanup and not error:
            await self.db.delete(current)
            return True
        if retry is not None:
            current.attempt += 1
            current.available_at = func.now() + retry
        else:
            current.available_at = None
        if not job.cleanup:
            version = await self.db.get(DocumentVersion, job.version_id, with_for_update=True)
            if version:
                version.error_code = error
                if retry is not None:
                    version.status = VersionStatus.CHUNKED
                elif error:
                    version.status = VersionStatus.FAILED
                else:
                    version.status = VersionStatus.INDEXED
                    await self.retire(job.version_id, keep=job.collection)
        return True


class ReconciliationRepository(Repository):
    async def try_lead(self, bucket: str, collection: str) -> bool:
        # The two-int namespace cannot contend with the worker's single-int locks.
        return bool(
            await self.db.scalar(
                select(func.pg_try_advisory_lock(func.hashtext(bucket), func.hashtext(collection)))
            )
        )

    async def collections(self) -> list[str]:
        return list(await self.db.scalars(select(VectorCollection.collection)))

    async def destinations(
        self, bucket: str, collection: str, versions: set[UUID]
    ) -> dict[UUID, tuple[VectorJob, VersionStatus | None]]:
        rows = await self.db.execute(
            select(VectorJob, DocumentVersion.status)
            .outerjoin(DocumentVersion, DocumentVersion.id == VectorJob.version_id)
            .where(
                VectorJob.collection == collection,
                VectorJob.bucket == bucket,
                VectorJob.version_id.in_(versions),
            )
        )
        return {job.version_id: (job, status) for job, status in rows}

    async def completed(
        self, bucket: str, collection: str, cursor: UUID
    ) -> list[tuple[UUID, UUID, int]]:
        rows = await self.db.execute(
            select(VectorJob.version_id, VectorJob.run_id, DocumentVersion.chunk_count)
            .join(DocumentVersion, DocumentVersion.id == VectorJob.version_id)
            .where(
                VectorJob.collection == collection,
                VectorJob.bucket == bucket,
                VectorJob.version_id > cursor,
                VectorJob.available_at.is_(None),
                VectorJob.cleanup.is_(False),
                DocumentVersion.status == VersionStatus.INDEXED,
            )
            .order_by(VectorJob.version_id)
            .limit(100)
        )
        return list(rows.tuples())

    async def requeue(self, bucket: str, collection: str, version_id: UUID, run_id: UUID) -> bool:
        # Recheck the generation after external I/O, under the version lock.
        version = await self.db.get(DocumentVersion, version_id, with_for_update=True)
        if not version or version.status != VersionStatus.INDEXED:
            return False
        changed = await self.db.scalar(
            update(VectorJob)
            .where(
                VectorJob.version_id == version_id,
                VectorJob.collection == collection,
                VectorJob.bucket == bucket,
                VectorJob.run_id == run_id,
                VectorJob.cleanup.is_(False),
                VectorJob.available_at.is_(None),
            )
            .values(run_id=uuid4(), attempt=0, available_at=func.now())
            .returning(VectorJob.version_id)
        )
        if changed is None:
            return False
        version.status = VersionStatus.CHUNKED
        return True
