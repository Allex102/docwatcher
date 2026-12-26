"""PostgreSQL coverage for advanced retrieval, without requiring downloaded models."""

import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.dto import Result
from docwatcher.exceptions import SearchUnavailable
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
from docwatcher.schemas import Hit, Payload

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Needs PostgreSQL"),
]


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
    config = Settings(_env_file="env.example")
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


async def test_advanced_keyword_scope_and_history(corpus: Corpus) -> None:
    api = corpus.api
    args = {"query": "Подскажите, пожалуйста, об отпусках", "mode": "keyword"}
    response = await api.post("search", json=args)
    assert response.status_code == 200, response.text
    (item,) = response.json()
    assert item["chunk_id"] == str(corpus.hits[0].id) and item["score_type"] == "keyword"
    excluded: list[dict[str, object]] = [
        {"filename": "order.pdf"},
        {"page_from": 3},
        {"page_to": 1},
        {"format": "txt"},
    ]
    for extra in excluded:
        assert (await api.post("search", json={**args, **extra})).json() == []
    response = await api.post(
        "chat/completions",
        json={
            "question": "Отпуск",
            "mode": "keyword",
            "extractive": True,
            "filename": "policy.pdf",
            "page_from": 2,
            "page_to": 2,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["answer"] == "Отпуск на 37 календарных дней. [1]"
    assert (await api.get("chat/history")).json()[0]["response"] == response.json()
    for query in (
        "Сколько дней длится отпуск и сколько дней хранятся копии?",
        "Правда ли, что отпуск составляет 28 дней, а копии хранятся 99 дней?",
    ):
        multi = await api.post("search", json={"query": query, "mode": "keyword"})
        assert {row["filename"] for row in multi.json()} == {"policy.pdf", "order.pdf"}
    corpus.vector.search.assert_not_awaited()
    # A newly uploaded version invalidates the old index even before ingestion.
    async with corpus.factory.begin() as session:
        doc = await session.get(Document, UUID(item["document_id"]))
        assert doc is not None
        session.add(
            DocumentVersion(
                tenant_id=doc.tenant_id,
                document_id=doc.id,
                version=2,
                filename="updated.pdf",
                object_key=str(uuid4()),
                size_bytes=100,
                content_hash="new",
            )
        )
    assert (await api.post("search", json=args)).json() == []


async def test_advanced_hybrid_rerank_rechecks_generation(corpus: Corpus) -> None:
    api = corpus.api
    args = {"query": "Отпуск", "mode": "hybrid"}
    response = await api.post("search", json=args)
    assert response.status_code == 200, response.text
    assert [r["filename"] for r in response.json()] == ["order.pdf", "policy.pdf"]
    assert {r["score_type"] for r in response.json()} == {"rrf"}
    assert corpus.hits[2].payload.run_id not in corpus.vector.search.await_args.args[2]

    async def reindex(query: str, results: list[Result]) -> list[Hit]:
        assert [r.passage.filename for r in results] == ["order.pdf", "policy.pdf"]
        async with corpus.factory.begin() as session:
            await session.execute(
                update(VectorJob)
                .where(VectorJob.run_id == corpus.hits[0].payload.run_id)
                .values(run_id=uuid4())
            )
        return [r.hit.model_copy(update={"score_type": "rerank"}) for r in reversed(results)]

    corpus.ranker.rank.side_effect = reindex
    response = await api.post("search", json={**args, "rerank": True, "top_k": 1})
    assert response.status_code == 200, response.text
    assert [r["filename"] for r in response.json()] == ["order.pdf"]
    assert response.json()[0]["score_type"] == "rerank"


async def test_advanced_reranker_failure_is_explicit(corpus: Corpus) -> None:
    api = corpus.api
    corpus.ranker.rank.side_effect = SearchUnavailable
    args = {"mode": "keyword", "rerank": True}
    for path, key in [("search", "query"), ("chat/completions", "question")]:
        response = await api.post(path, json={**args, key: "Отпуск"})
        assert response.status_code == 503
        assert response.json()["code"] == "search_unavailable"
    assert (await api.get("chat/history")).json() == []
    assert (await api.post("search", json={**args, "query": "несуществующий"})).json() == []
    assert corpus.ranker.rank.await_count == 2


async def test_advanced_one_hit_cannot_cite_number_split_by_indexing(corpus: Corpus) -> None:
    api = corpus.api
    text = "7 календарных дней."
    async with corpus.factory.begin() as s:
        first = await s.get(DocumentChunk, corpus.hits[0].id)
        version = await s.get(DocumentVersion, corpus.hits[0].payload.version_id)
        assert first and version
        version.chunk_count = 2
        first.content = "Отпуск на 3"
        first.end_offset = len(first.content)
        s.add(
            DocumentChunk(
                id=uuid4(),
                tenant_id=first.tenant_id,
                document_id=first.document_id,
                version=first.version,
                chunk_index=1,
                page_number=2,
                start_offset=first.end_offset,
                end_offset=first.end_offset + len(text),
                content=text,
                content_hash="second",
                attributes={"format": "pdf"},
            )
        )
    corpus.model.complete.return_value = Generation(
        json.dumps({"claims": [{"source": 1, "quote": text, "text": text}], "has_conflict": False}),
        "stop",
    )
    response = await api.post(
        "chat/completions",
        json={"question": "календарных", "mode": "keyword", "top_k": 1, "extractive": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["reason"] == "invalid_citation"
    prompt = json.loads(corpus.model.complete.await_args.args[0][1]["content"])
    assert [p["content"] for p in prompt["passages"]] == [" календарных дней."]


async def test_advanced_hybrid_propagates_unavailable(corpus: Corpus) -> None:
    api = corpus.api
    corpus.vector.search.side_effect = SearchUnavailable
    response = await api.post("search", json={"query": "отпуск", "mode": "hybrid"})
    assert response.status_code == 503
    assert response.json()["code"] == "search_unavailable"
