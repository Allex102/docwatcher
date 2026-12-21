"""Opt-in test against real TEI, Qdrant and the Kafka ingestion stack."""

import asyncio
import math
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.models import Membership, Tenant, User


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires vectors profile")
async def test_vector_stack() -> None:
    settings = Settings()
    assert settings.app_env == "testing"
    tenant, user = uuid4(), uuid4()
    engine = create_async_engine(database_url(settings.db))
    factory = async_sessionmaker(engine)
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(user)}
    path = "/api/v1/documents"
    try:
        async with factory.begin() as session:
            session.add(Tenant(id=tenant, name="Vector integration"))
            session.add(User(id=user, email=f"{user}@example.org", password_hash="!"))
            await session.flush()
            session.add(Membership(tenant_id=tenant, user_id=user, role="owner"))

        async with (
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{settings.api_port}", headers=headers, timeout=15
            ) as api,
            httpx.AsyncClient(base_url=str(settings.qdrant_url), trust_env=False) as db,
        ):
            data = ("привет_мир_" * (1 + settings.chunk_size // 11))[: settings.chunk_size + 1]
            response = await api.post(path, files={"file": ("vector.txt", data.encode())})
            assert response.status_code == 201, response.text
            document_id = response.json()["document_id"]
            url = f"{path}/{document_id}"

            async def points() -> dict[str, str]:
                response = await db.post(
                    f"/collections/{settings.qdrant_collection}/points/scroll",
                    json={
                        "filter": {"must": [{"key": "tenant_id", "match": {"value": str(tenant)}}]},
                        "with_payload": True,
                        "with_vector": True,
                        "limit": 10,
                    },
                )
                rows = response.raise_for_status().json()["result"]["points"]
                for row in rows:
                    assert len(row["vector"]) == 384
                    assert math.hypot(*row["vector"]) == pytest.approx(1, abs=1e-5)
                    assert row["payload"]["document_id"] == document_id
                    assert "content" not in row["payload"]
                return {row["id"]: row["payload"]["run_id"] for row in rows}

            async def indexed() -> dict[str, str]:
                async with asyncio.timeout(150):
                    while True:
                        version = (await api.get(url)).raise_for_status().json()["versions"][0]
                        assert version["status"] != "failed", version
                        if version["status"] == "indexed":
                            return await points()
                        await asyncio.sleep(0.5)

            try:
                first = await indexed()
                assert len(first) == 2
                queued = await api.post(url + "/reindex")
                assert queued.status_code == 202 and queued.json() == {"queued": 1}
                second = await indexed()
                assert first.keys() == second.keys() and first != second
            finally:
                assert (await api.delete(url)).status_code == 204
            async with asyncio.timeout(30):
                while await points():
                    await asyncio.sleep(0.25)
    finally:
        async with factory.begin() as session:
            await session.execute(delete(Membership).where(Membership.tenant_id == tenant))
            await session.execute(delete(User).where(User.id == user))
            await session.execute(delete(Tenant).where(Tenant.id == tenant))
        await engine.dispose()
