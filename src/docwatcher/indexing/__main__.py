import asyncio
import logging

import httpx
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from docwatcher.config import Settings
from docwatcher.database import database_url

from .embeddings import TEI, Embeddings
from .qdrant import Qdrant
from .worker import run_once


async def main() -> None:
    settings = Settings()
    if not settings.s3:
        raise RuntimeError("Configure S3 bucket")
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
            embed = Embeddings(
                TEI(model, settings.embedding_model, settings.embedding_revision),
                settings.embedding_batch_size,
            )
            store = Qdrant(db, settings.qdrant_collection)
            while True:
                if not await run_once(engine, settings.s3.bucket, embed, store):
                    await asyncio.sleep(5)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
