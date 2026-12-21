"""Opt-in smoke test against the running Compose stack."""

import asyncio
import json
import os
from uuid import UUID, uuid4

import pytest
from aiokafka import AIOKafkaConsumer  # type: ignore[import-untyped]
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.models import DocumentChunk, DocumentVersion, Membership, Tenant, User


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_KAFKA_TESTS") != "1", reason="Requires running Compose stack")
async def test_ingestion_stack() -> None:
    settings = Settings()
    assert settings.app_env == "testing"
    tenant, user = uuid4(), uuid4()
    engine = create_async_engine(database_url(settings.db))
    factory = async_sessionmaker(engine)
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(user)}
    path = "/api/v1/documents"
    try:
        async with factory.begin() as session:
            session.add(Tenant(id=tenant, name="Kafka integration"))
            session.add(User(id=user, email=f"{user}@example.org", password_hash="!"))
            await session.flush()
            session.add(Membership(tenant_id=tenant, user_id=user, role="owner"))

        async with AsyncClient(
            base_url=f"http://127.0.0.1:{settings.api_port}", headers=headers, timeout=15
        ) as client:
            response = await client.post(
                path, files={"file": ("sample.txt", b"a" * (settings.chunk_size + 1))}
            )
            assert response.status_code == 201, response.text
            url = path + "/" + response.json()["document_id"]
            try:
                empty = await client.post(url + "/versions", files={"file": ("empty.txt", b"  ")})
                assert empty.status_code == 201
                async with asyncio.timeout(45):
                    while True:
                        versions = (await client.get(url)).json()["versions"]
                        if versions[0]["status"] == "failed" and versions[1]["status"] in {
                            "chunked",
                            "indexed",
                        }:
                            break
                        await asyncio.sleep(0.25)
                assert versions[1]["chunk_count"] == 2
                assert versions[0]["error_code"] == "extraction_failed"
                async with factory() as session:
                    version_id = await session.scalar(
                        select(DocumentVersion.id).where(
                            DocumentVersion.tenant_id == tenant, DocumentVersion.version == 2
                        )
                    )
                assert isinstance(version_id, UUID)
                async with (
                    asyncio.timeout(20),
                    AIOKafkaConsumer(
                        "document.ingestion.dlq",
                        bootstrap_servers=settings.kafka_bootstrap_servers,
                        group_id=None,
                        enable_auto_commit=False,
                        auto_offset_reset="earliest",
                    ) as consumer,
                ):
                    async for record in consumer:
                        if record.key == version_id.bytes:
                            assert json.loads(record.value) == {
                                "version_id": str(version_id),
                                "attempt": 1,
                                "error_code": "extraction_failed",
                            }
                            break
                async with asyncio.timeout(60):
                    while True:
                        queued = await client.post(url + "/versions/1/reprocess")
                        if queued.status_code != 409:
                            break
                        assert (await client.get(url)).json()["versions"][1]["status"] in {
                            "embedding",
                            "indexed",
                            "chunked",
                        }
                        await asyncio.sleep(0.25)
                assert queued.status_code == 202
                assert queued.json()["status"] == "pending"
                async with asyncio.timeout(45):
                    while True:
                        versions = (await client.get(url)).json()["versions"]
                        if versions[1]["status"] in {"chunked", "embedding", "indexed"}:
                            break
                        await asyncio.sleep(0.25)
                assert len(versions) == 2 and versions[1]["chunk_count"] == 2
                assert versions[0]["status"] == "failed"
            finally:
                assert (await client.delete(url)).status_code == 204
            async with factory() as session:
                assert (
                    await session.scalar(
                        select(DocumentChunk.id).where(DocumentChunk.tenant_id == tenant)
                    )
                    is None
                )
    finally:
        async with factory.begin() as session:
            await session.execute(delete(Membership).where(Membership.tenant_id == tenant))
            await session.execute(delete(User).where(User.id == user))
            await session.execute(delete(Tenant).where(Tenant.id == tenant))
        await engine.dispose()
