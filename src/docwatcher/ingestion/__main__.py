import asyncio
import json
import logging
from argparse import ArgumentParser
from contextlib import closing

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition  # type: ignore[import-untyped]
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.documents.storage import DocumentStorage
from docwatcher.ingestion.enums import KafkaTopics
from docwatcher.ingestion.maintenance import maintain
from docwatcher.ingestion.outbox import PUBLISH_LEASE, Factory, publish_batch, recover
from docwatcher.ingestion.pipeline import process
from docwatcher.observability import metrics, queues
from docwatcher.schemas import Message

logger = logging.getLogger("docwatcher.ingestion")


async def publish(factory: Factory, bucket: str, producer: AIOKafkaProducer) -> None:
    async def send(message: Message) -> None:
        async with asyncio.timeout(PUBLISH_LEASE.total_seconds() - 5):
            await producer.send_and_wait(
                KafkaTopics.DLQ if message.error_code else KafkaTopics.TOPIC,
                message.model_dump_json(exclude_none=True).encode(),
                key=message.version_id.bytes,
            )
            metrics.published.labels("dlq" if message.error_code else "ingestion").inc()

    loop = asyncio.get_running_loop()
    next_check = 0.0
    while True:
        if loop.time() >= next_check:
            count = await recover(factory, bucket, apply=True)
            if count:
                logger.info(json.dumps({"event": "ingestion_recovered", "count": count}))
            next_check = loop.time() + 60
        if not await publish_batch(factory, bucket, send):
            await asyncio.sleep(0.5)


async def consume(
    factory: Factory, storage: DocumentStorage, settings: Settings, producer: AIOKafkaProducer
) -> None:
    async with AIOKafkaConsumer(
        KafkaTopics.TOPIC,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id="docwatcher-ingestion-v1",
        auto_offset_reset="earliest",
        enable_auto_commit=False,
        max_poll_interval_ms=(settings.ingestion_timeout + 180) * 1000,
    ) as consumer:
        async for record in consumer:
            try:
                message = Message.model_validate_json(record.value or b"")
                if message.error_code is not None or record.key != message.version_id.bytes:
                    raise ValueError
            except ValueError:
                failure = {
                    "error_code": "invalid_message",
                    "topic": record.topic,
                    "partition": record.partition,
                    "offset": record.offset,
                }
                await producer.send_and_wait(KafkaTopics.DLQ, json.dumps(failure).encode())
                metrics.published.labels("dlq").inc()
            else:
                await process(factory, storage, settings, message)

            await consumer.commit(
                {TopicPartition(record.topic, record.partition): record.offset + 1}
            )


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
                with closing(DocumentStorage(settings.s3)) as storage:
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
