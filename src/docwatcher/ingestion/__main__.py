import asyncio
import json
import logging
from argparse import ArgumentParser
from contextlib import closing

from aiokafka import AIOKafkaProducer  # type: ignore[import-untyped]
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.infrastructure.kafka import consume, publish
from docwatcher.infrastructure.s3 import S3Storage
from docwatcher.ingestion.maintenance import maintain
from docwatcher.ingestion.outbox import recover
from docwatcher.observability import metrics, queues

logger = logging.getLogger("docwatcher.ingestion")


async def main() -> None:
    parser = ArgumentParser()
    parser.add_argument("role", choices=["publisher", "worker", "recover"])
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    role = args.role
    if role != "recover" and (args.apply or args.dry_run):
        parser.error("--apply and --dry-run are only valid for recover")
    settings = Settings()
    if not settings.s3:
        parser.error("Configure S3 first")
    engine = create_async_engine(
        database_url(settings.db), pool_pre_ping=True, hide_parameters=True
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        if role == "recover":
            count = await recover(factory, settings.s3.bucket, apply=args.apply)
            print(json.dumps({"dry_run": not args.apply, "count": count}))
            return
        # Expose zero before the first delivery so increase() sees the first DLQ event.
        metrics.published.labels("dlq")
        if role == "publisher":
            metrics.published.labels("ingestion")
        with metrics.serve(settings):
            async with AIOKafkaProducer(
                bootstrap_servers=settings.kafka_bootstrap_servers, enable_idempotence=True
            ) as producer:
                logger.info("Starting %s", role)
                with closing(S3Storage(settings.s3)) as storage:
                    if role == "publisher":
                        async with asyncio.TaskGroup() as tasks:
                            tasks.create_task(maintain(factory, storage))
                            if settings.metrics_port:
                                tasks.create_task(queues.monitor(factory, settings.s3.bucket))
                            await publish(factory, settings.s3.bucket, producer)
                    else:
                        await consume(factory, storage, settings, producer)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(main())
