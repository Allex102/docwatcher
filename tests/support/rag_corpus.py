"""Isolated PostgreSQL corpus with scoped JWT accounts and mock inference."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.auth.security import hash_password
from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.dto.search import Hit, Payload
from docwatcher.llm.provider import Generation
from docwatcher.main import create_app
from docwatcher.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    Membership,
    Tenant,
    User,
    VectorJob,
)
from docwatcher.rag.generation import Generator
from docwatcher.schemas.auth import TokenPair
from tests.support.jwt_api import PASSWORD, accept, invite


@dataclass
class Corpus:
    api: httpx.AsyncClient
    hits: list[Hit]
    vector: Mock
    ranker: Mock
    factory: async_sessionmaker[AsyncSession]
    model: Mock


@pytest.fixture
async def corpus() -> AsyncIterator[Corpus]:
    config = Settings(_env_file="env.example", jwt_secret_key=SecretStr(uuid4().hex))
    assert config.app_env == "testing" and config.s3
    app = create_app(config)
    tenant, owner, peer = uuid4(), uuid4(), uuid4()
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(owner)}
    async with (
        app.router.lifespan_context(app),
        app.state.engine.connect() as conn,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/", headers=headers
        ) as client,
    ):
        # The outer transaction is rolled back on connection close, even on failure.
        await conn.begin()
        factory = async_sessionmaker(conn, join_transaction_mode="create_savepoint")
        app.state.session_factory = factory
        hits = []
        async with factory.begin() as s:
            s.add(Tenant(id=tenant, name="Retrieval"))
            for user in (owner, peer):
                s.add(User(id=user, email=f"{user}@example.org", password_hash="!"))
            await s.flush()
            for user in (owner, peer):
                s.add(Membership(tenant_id=tenant, user_id=user, role="owner"))
            await s.flush()
            for i, (filename, page, content) in enumerate(
                [
                    ("policy.pdf", 2, "Отпуск на 37 календарных дней."),
                    ("order.pdf", 5, "Резервные копии хранятся 147 дней."),
                    ("secret.pdf", 2, "Отпуск на 99 календарных дней."),
                ]
            ):
                doc, version, run, chunk = uuid4(), uuid4(), uuid4(), uuid4()
                s.add(
                    Document(
                        id=doc, tenant_id=tenant, owner_id=peer if i == 2 else owner, title=filename
                    )
                )
                await s.flush()
                s.add(
                    DocumentVersion(
                        id=version,
                        tenant_id=tenant,
                        document_id=doc,
                        version=1,
                        filename=filename,
                        object_key=str(version),
                        size_bytes=128,
                        content_hash=str(chunk),
                        status=VersionStatus.INDEXED,
                        chunk_count=1,
                    )
                )
                await s.flush()
                s.add(
                    DocumentChunk(
                        id=chunk,
                        tenant_id=tenant,
                        document_id=doc,
                        version=1,
                        chunk_index=0,
                        page_number=page,
                        start_offset=0,
                        end_offset=len(content),
                        content=content,
                        content_hash=str(chunk),
                        attributes={"format": "pdf"},
                    )
                )
                s.add(
                    VectorJob(
                        version_id=version,
                        document_id=doc,
                        tenant_id=tenant,
                        bucket=config.s3.bucket,
                        collection=config.qdrant_collection,
                        model=config.model_version,
                        run_id=run,
                        available_at=None,
                        cleanup=False,
                        attempt=0,
                    )
                )
                hits.append(
                    Hit(
                        id=chunk,
                        score=0.9,
                        payload=Payload(run_id=run, version_id=version, content_hash=str(chunk)),
                    )
                )
        vector = Mock(search=AsyncMock(return_value=[hits[1], hits[2]]))
        ranker = Mock(rank=AsyncMock())
        app.state.retriever = vector
        app.state.reranker = ranker
        model = Mock(
            count_tokens=AsyncMock(return_value=100),
            complete=AsyncMock(
                return_value=Generation(
                    json.dumps(
                        {
                            "claims": [
                                {
                                    "source": 1,
                                    "text": "Можно отдыхать.",
                                    "quote": "Отпуск на 37 календарных дней.",
                                }
                            ],
                            "has_conflict": False,
                        }
                    ),
                    "stop",
                )
            ),
        )
        app.state.generator = Generator(model, config)
        yield Corpus(client, hits, vector, ranker, factory, model)


@pytest.fixture
async def sharing(corpus: Corpus) -> tuple[TokenPair, TokenPair, UUID, UUID]:
    api = corpus.api
    tenant = api.headers.pop("X-Tenant-ID")
    owner_id = UUID(api.headers.pop("X-User-ID"))
    async with corpus.factory.begin() as db:
        user = await db.get(User, owner_id)
        policy = await db.get(DocumentChunk, corpus.hits[0].id)
        order = await db.get(DocumentChunk, corpus.hits[1].id)
        assert user and policy and order
        user.password_hash = await hash_password(SecretStr(PASSWORD))
        email, policy_id, order_id = user.email, policy.document_id, order.document_id
    login = await api.post(
        "auth/login", json={"email": email, "password": PASSWORD, "tenant_id": tenant}
    )
    owner = TokenPair.model_validate(login.raise_for_status().json())
    viewer = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "viewer"))
    return owner, viewer, policy_id, order_id
