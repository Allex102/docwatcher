import asyncio
import json
import logging
from argparse import ArgumentParser

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition  # type: ignore[import-untyped]
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.documents.storage import DocumentStorage
from docwatcher.ingestion.pipeline import Factory, Message, process, publish_batch

TOPIC = "document.uploaded"
DLQ = "document.ingestion.dlq"
logger = logging.getLogger("docwatcher.ingestion")


async def publish(factory: Factory, bucket: str, producer: AIOKafkaProducer) -> None:
    async def send(message: Message) -> None:
        await producer.send_and_wait(
            DLQ if message.error_code else TOPIC,
            message.model_dump_json(exclude_none=True).encode(),
            key=message.version_id.bytes,
        )

    while True:
        if not await publish_batch(factory, bucket, send):
            await asyncio.sleep(0.5)


async def consume(
    factory: Factory, storage: DocumentStorage, settings: Settings, producer: AIOKafkaProducer
) -> None:
    async with AIOKafkaConsumer(
        TOPIC,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id="docwatcher-ingestion-v1",
        auto_offset_reset="earliest",
        enable_auto_commit=False,
    ) as consumer:
        async for record in consumer:
            try:
                message = Message.model_validate_json(record.value or b"")
                if message.error_code is not None or record.key != message.version_id.bytes:
                    raise ValueError
            except ValueError:
                # Don't copy arbitrary payloads to logs or the DLQ.
                failure = {
                    "error_code": "invalid_message",
                    "partition": record.partition,
                    "offset": record.offset,
                }
                await producer.send_and_wait(DLQ, json.dumps(failure).encode())
            else:
                await process(factory, storage, settings, message)
            # Never advance past a failed DB commit. On failure the process restarts
            # and Kafka delivers the same offset to the group again.
            await consumer.commit(
                {TopicPartition(record.topic, record.partition): record.offset + 1}
            )


async def main() -> None:
    parser = ArgumentParser()
    parser.add_argument("role", choices=["publisher", "worker"])
    role = parser.parse_args().role
    settings = Settings()
    if not settings.s3:
        parser.error("Configure S3 first")
    engine = create_async_engine(
        database_url(settings.db), pool_pre_ping=True, hide_parameters=True
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers, enable_idempotence=True
        ) as producer:
            logger.info("Starting %s", role)
            if role == "publisher":
                await publish(factory, settings.s3.bucket, producer)
            else:
                storage = DocumentStorage(settings.s3)
                try:
                    await consume(factory, storage, settings, producer)
                finally:
                    storage.close()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
