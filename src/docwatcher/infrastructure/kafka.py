import asyncio
import json
import logging

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition  # type: ignore[import-untyped]

from docwatcher.config import Settings
from docwatcher.documents.storage import DocumentStorage
from docwatcher.ingestion.enums import KafkaTopics
from docwatcher.ingestion.message import Message
from docwatcher.ingestion.outbox import PUBLISH_LEASE, Factory, publish_batch, recover
from docwatcher.ingestion.pipeline import process
from docwatcher.observability import metrics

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
