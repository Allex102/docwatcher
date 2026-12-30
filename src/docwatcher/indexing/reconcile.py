"""Repair delayed writes and missing vectors without touching foreign buckets."""

import json
import logging
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from docwatcher.documents.enums import VersionStatus
from docwatcher.infrastructure.qdrant import Qdrant, match
from docwatcher.infrastructure.unit_of_work import repository_transaction
from docwatcher.observability import metrics

from .repository import ReconciliationRepository

logger = logging.getLogger(__name__)
STORE_ERRORS = (httpx.HTTPError, ValueError, TypeError, KeyError)


async def reconcile(engine: AsyncEngine, bucket: str, store: Qdrant) -> tuple[int, int]:
    async with repository_transaction(engine, ReconciliationRepository) as repo:
        collections = await repo.collections()
    removed = queued = 0
    for collection in collections:
        target = store.target(collection)
        try:
            async for points in target.pages(bucket):
                # Check PostgreSQL after reading Qdrant. Filter destructive writes by
                # generation, so even an intervening upsert of the same ID is safe.
                keys = {
                    (UUID(p["payload"]["version_id"]), UUID(p["payload"]["run_id"])) for p in points
                }
                if not keys:
                    continue
                async with repository_transaction(engine, ReconciliationRepository) as repo:
                    live = await repo.destinations(bucket, collection, {key[0] for key in keys})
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
        except STORE_ERRORS as exc:
            # A retired destination can stay unavailable after a collection switch.
            kind = "active" if collection == store.collection else "retired"
            metrics.reconcile_errors.labels("sweep", kind).inc()
            logger.warning(
                json.dumps(
                    {
                        "event": "reconcile_sweep_failed",
                        "collection": collection,
                        "type": type(exc).__name__,
                    }
                )
            )

    # Compare completed generations with PostgreSQL, including missing collections.
    cursor = UUID(int=0)
    while True:
        async with repository_transaction(engine, ReconciliationRepository) as repo:
            rows = await repo.completed(bucket, store.collection, cursor)
        if not rows:
            return removed, queued
        for version_id, run_id, expected in rows:
            cursor = version_id
            try:
                count = await store.count(version_id, run_id)
            except STORE_ERRORS:
                metrics.reconcile_errors.labels("count", "active").inc()
                raise
            if count == expected:
                continue
            async with repository_transaction(engine, ReconciliationRepository) as repo:
                if await repo.requeue(bucket, store.collection, version_id, run_id):
                    queued += 1
