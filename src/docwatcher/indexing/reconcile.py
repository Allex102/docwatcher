"""Repair delayed writes and missing vectors without touching foreign buckets."""

from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from docwatcher.documents.enums import VersionStatus
from docwatcher.infrastructure.qdrant import Qdrant, match
from docwatcher.models import DocumentVersion, VectorCollection, VectorJob


async def reconcile(engine: AsyncEngine, bucket: str, store: Qdrant) -> tuple[int, int]:
    async with AsyncSession(engine) as session:
        collections = list(await session.scalars(select(VectorCollection.collection)))
    removed = queued = 0
    for collection in collections:
        target = store.target(collection)
        async for points in target.pages(bucket):
            # Check PostgreSQL after reading Qdrant. Filter destructive writes by
            # generation, so even an intervening upsert of the same ID is safe.
            keys = {
                (UUID(p["payload"]["version_id"]), UUID(p["payload"]["run_id"])) for p in points
            }
            async with AsyncSession(engine) as session:
                destinations = await session.execute(
                    select(VectorJob, DocumentVersion.status)
                    .outerjoin(DocumentVersion, DocumentVersion.id == VectorJob.version_id)
                    .where(
                        VectorJob.collection == collection,
                        VectorJob.bucket == bucket,
                        VectorJob.version_id.in_([key[0] for key in keys]),
                    )
                )
                live = {job.version_id: (job, status) for job, status in destinations}
            for version_id, run_id in keys:
                if version_id in live:
                    job, status = live[version_id]
                    if (
                        job.cleanup
                        or job.available_at is not None
                        or status != VersionStatus.INDEXED
                        or job.run_id == run_id
                    ):
                        continue
                await target.delete(
                    {
                        "must": [
                            match("bucket", bucket),
                            match("version_id", version_id),
                            match("run_id", run_id),
                        ]
                    }
                )
                removed += 1

    # Compare completed generations with PostgreSQL, including missing collections.
    cursor = UUID(int=0)
    while True:
        async with AsyncSession(engine) as session:
            rows = (
                await session.execute(
                    select(VectorJob.version_id, VectorJob.run_id, DocumentVersion.chunk_count)
                    .join(DocumentVersion, DocumentVersion.id == VectorJob.version_id)
                    .where(
                        VectorJob.collection == store.collection,
                        VectorJob.bucket == bucket,
                        VectorJob.version_id > cursor,
                        VectorJob.available_at.is_(None),
                        VectorJob.cleanup.is_(False),
                        DocumentVersion.status == VersionStatus.INDEXED,
                    )
                    .order_by(VectorJob.version_id)
                    .limit(100)
                )
            ).all()
        if not rows:
            return removed, queued
        for version_id, run_id, expected in rows:
            cursor = version_id
            if await store.count(version_id, run_id) == expected:
                continue
            async with AsyncSession(engine) as session, session.begin():
                version = await session.get(DocumentVersion, version_id, with_for_update=True)
                if not version or version.status != VersionStatus.INDEXED:
                    continue
                changed = await session.scalar(
                    update(VectorJob)
                    .where(
                        VectorJob.version_id == version_id,
                        VectorJob.collection == store.collection,
                        VectorJob.run_id == run_id,
                        VectorJob.cleanup.is_(False),
                        VectorJob.available_at.is_(None),
                    )
                    .values(run_id=uuid4(), attempt=0, available_at=func.now())
                    .returning(VectorJob.version_id)
                )
                if changed:
                    version.status = VersionStatus.CHUNKED
                    queued += 1
