import asyncio
import json
import logging
import re

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.indexing.embeddings import Embeddings
from docwatcher.infrastructure.qdrant import Qdrant
from docwatcher.infrastructure.tei import TEI
from docwatcher.infrastructure.unit_of_work import repository_transaction
from docwatcher.observability import metrics

from .reconcile import STORE_ERRORS, reconcile
from .repository import ReconciliationRepository
from .worker import run_once

logger = logging.getLogger(__name__)


async def periodic_reconcile(
    engine: AsyncEngine, bucket: str, store: Qdrant, interval: int
) -> None:
    while True:
        # NullPool releases the session lock when the dedicated connection closes.
        async with engine.connect() as conn:
            async with repository_transaction(conn, ReconciliationRepository) as repo:
                leader = await repo.try_lead(bucket, store.collection)
            if leader:
                try:
                    removed, queued = await reconcile(engine, bucket, store)
                    logger.info(
                        json.dumps(
                            {"event": "vector_reconcile", "removed": removed, "queued": queued}
                        )
                    )
                except STORE_ERRORS as exc:
                    logger.error(
                        json.dumps({"event": "reconcile_failed", "type": type(exc).__name__})
                    )
        await asyncio.sleep(interval)


async def main() -> None:
    settings = Settings()
    if not settings.s3:
        raise RuntimeError("Configure S3 bucket")
    if settings.app_env == "production" and not re.fullmatch(
        r"[a-fA-F0-9]{40}", settings.embedding_revision
    ):
        raise RuntimeError("Pin EMBEDDING_REVISION to the full model commit in production")
    engine = create_async_engine(
        database_url(settings.db), poolclass=NullPool, hide_parameters=True
    )
    try:
        async with (
            httpx.AsyncClient(
                base_url=str(settings.embedding_url),
                timeout=settings.embedding_timeout,
                trust_env=False,
            ) as model,
            httpx.AsyncClient(
                base_url=str(settings.qdrant_url), timeout=settings.qdrant_timeout, trust_env=False
            ) as db,
        ):
            provider = TEI(model, settings.embedding_model, settings.embedding_revision)
            embed = Embeddings(provider, settings.embedding_batch_size, settings.cache_limit)
            store = Qdrant(db, settings.qdrant_collection)
            try:
                await provider.verify(probe=True)
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                # The per-job check still blocks writes. Never block cleanup on TEI.
                logger.error(
                    json.dumps({"event": "model_probe_failed", "type": type(exc).__name__})
                )
            with metrics.serve(settings):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(
                        periodic_reconcile(
                            engine, settings.s3.bucket, store, settings.indexer_reconcile_seconds
                        )
                    )
                    while True:
                        if not await run_once(engine, settings.s3.bucket, embed, store):
                            await asyncio.sleep(settings.indexer_poll_seconds)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
