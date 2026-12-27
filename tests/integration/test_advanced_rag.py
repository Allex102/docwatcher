"""PostgreSQL coverage for advanced retrieval, without requiring downloaded models."""

import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.dto import Result
from docwatcher.exceptions import SearchUnavailable
from docwatcher.llm.planner import Plan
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
from docwatcher.schemas import Hit, Payload, Usage
from tests.rag_samples import tool_call


def planned(name: str, **args: object) -> Plan:
    return Plan(tool_call(name, **args), Usage(prompt_tokens=5, completion_tokens=2))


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


@pytest.mark.parametrize("lookup", ["get_document_metadata", "get_document_versions"])
async def test_agent_catalog_and_fallback(corpus: Corpus, lookup: str) -> None:
    corpus.model.plan = AsyncMock(
        side_effect=[planned("list_documents"), planned(lookup, document=1)]
    )
    response = await corpus.api.post(
        "chat/completions",
        json={"agentic": True, "question": "отпуск", "mode": "keyword", "page_to": 2},
    )
    assert response.status_code == 200, response.text
    messages = corpus.model.plan.await_args.args[0]
    listing = json.loads(messages[-1]["content"])
    assert listing == [{"document": 1, "filename": "policy.pdf", "version": 1}]
    assert response.json()["sources"][0]["filename"] == "policy.pdf"
    history = (await corpus.api.get("chat/history")).json()
    assert history[0]["response"] == response.json()


async def test_agent_narrowing_and_neighbor(corpus: Corpus) -> None:
    text = "Заявление подаётся заранее."
    async with corpus.factory.begin() as s:
        first = await s.get(DocumentChunk, corpus.hits[0].id)
        version = await s.get(DocumentVersion, corpus.hits[0].payload.version_id)
        assert first and version
        version.chunk_count = 2
        s.add(
            DocumentChunk(
                id=uuid4(),
                tenant_id=first.tenant_id,
                document_id=first.document_id,
                version=first.version,
                chunk_index=1,
                page_number=2,
                start_offset=first.end_offset + 1,
                end_offset=first.end_offset + 1 + len(text),
                content=text,
                content_hash="neighbor",
                attributes={"format": "pdf"},
            )
        )
    corpus.model.plan = AsyncMock(
        side_effect=[
            planned("list_documents"),
            planned("search_documents", query="отпуск", document=1),
            planned("get_related_chunks", chunk=1),
        ]
    )
    corpus.model.complete.return_value = Generation(
        json.dumps({"claims": [{"source": 2, "text": text, "quote": text}], "has_conflict": False}),
        "stop",
    )
    response = await corpus.api.post(
        "chat/completions",
        json={
            "agentic": True,
            "question": "Заявление на отпуск",
            "mode": "keyword",
            "filename": "policy.pdf",
        },
    )
    assert response.status_code == 200, response.text
    (citation,) = response.json()["sources"]
    assert citation["score_type"] == "adjacent" and citation["quote"] == text
    assert citation["version"] == 1 and citation["chunk_index"] == 1


async def test_agent_version_pair_requires_both_sources(corpus: Corpus) -> None:
    api = corpus.api
    async with corpus.factory.begin() as session:
        old = await session.get(DocumentVersion, corpus.hits[0].payload.version_id)
        job = await session.get(
            VectorJob,
            (
                corpus.hits[0].payload.version_id,
                Settings(_env_file="env.example").qdrant_collection,
            ),
        )
        assert old and job
        doc = old.document_id
        text = "Отпуск на 45 календарных дней."
        new = DocumentVersion(
            id=uuid4(),
            tenant_id=old.tenant_id,
            document_id=doc,
            version=2,
            filename=old.filename,
            object_key=str(uuid4()),
            size_bytes=128,
            content_hash="v2",
            status=VersionStatus.INDEXED,
            chunk_count=1,
        )
        session.add(new)
        await session.flush()
        session.add(
            DocumentChunk(
                id=uuid4(),
                tenant_id=old.tenant_id,
                document_id=doc,
                version=2,
                chunk_index=0,
                page_number=2,
                start_offset=0,
                end_offset=len(text),
                content=text,
                content_hash="v2",
                attributes={"format": "pdf"},
            )
        )
        session.add(
            VectorJob(
                version_id=new.id,
                document_id=doc,
                tenant_id=old.tenant_id,
                bucket=job.bucket,
                collection=job.collection,
                model=job.model,
                run_id=uuid4(),
                available_at=None,
                cleanup=False,
                attempt=0,
            )
        )
    filters = {"mode": "keyword", "document_id": str(doc)}
    hits = (await api.post("search", json={**filters, "query": "отпуск"})).json()
    assert [row["version"] for row in hits] == [2]
    corpus.model.plan = AsyncMock()
    args = {**filters, "question": "Сравни отпуск", "agentic": True, "compare_versions": [1, 2]}
    response = await api.post("chat/completions", json=args)
    assert response.status_code == 200, response.text
    assert response.json()["reason"] == "insufficient_evidence"
    prompt = json.loads(corpus.model.complete.await_args.args[0][1]["content"])
    assert [p["version"] for p in prompt["passages"]] == [1, 2]
    completion = json.loads(corpus.model.complete.return_value.content)
    completion["claims"].append({"source": 2, "quote": text, "text": text})
    corpus.model.complete.return_value = Generation(json.dumps(completion), "stop")
    response = await api.post("chat/completions", json=args)
    assert [s["version"] for s in response.json()["sources"]] == [1, 2]
    assert response.json()["answer"].startswith("Версия 1 — ")
    assert "Версия 2 — Отпуск на 45 календарных дней." in response.json()["answer"]
    assert response.json() in [item["response"] for item in (await api.get("chat/history")).json()]
    missing = await api.post("chat/completions", json={**args, "compare_versions": [2, 3]})
    assert missing.json()["reason"] == "no_results"
    assert corpus.model.complete.await_count == 2
    corpus.model.plan.assert_not_awaited()


async def test_agent_forbidden_tool_never_generates_or_saves(corpus: Corpus) -> None:
    corpus.model.plan = AsyncMock(return_value=planned("delete_document"))
    r = await corpus.api.post("chat/completions", json={"question": "q", "agentic": True})
    assert r.status_code == 503
    corpus.model.complete.assert_not_awaited()
    assert (await corpus.api.get("chat/history")).json() == []


async def test_agent_fallback_respects_tenant_even_for_same_owner(corpus: Corpus) -> None:
    tenant = uuid4()
    owner = UUID(corpus.api.headers["X-User-ID"])
    async with corpus.factory.begin() as session:
        first = await session.get(DocumentChunk, corpus.hits[0].id)
        assert first
        doc = str(first.document_id)
        session.add(Tenant(id=tenant, name="Empty tenant"))
        await session.flush()
        session.add(Membership(tenant_id=tenant, user_id=owner, role="owner"))

    corpus.model.plan = AsyncMock(
        side_effect=[planned("list_documents"), planned("list_documents")]
    )
    headers = {"X-Tenant-ID": str(tenant)}
    args = {"agentic": True, "question": "отпуск", "mode": "keyword", "document_id": doc}
    with patch("docwatcher.rag.service.logger.info") as log:
        response = await corpus.api.post("chat/completions", headers=headers, json=args)
    assert response.raise_for_status().json()["reason"] == "no_results"
    assert json.loads(corpus.model.plan.await_args.args[0][-1]["content"]) == []
    event = json.loads(log.call_args.args[0])
    assert event["agent_stop_reason"] == "duplicate" and event["fallback_search"]
    assert event["tools"] == ["list_documents", "search_documents"]
    assert event["useful_tool_calls"] == 0
    pair = await corpus.api.post(
        "chat/completions", headers=headers, json={**args, "compare_versions": [1, 2]}
    )
    assert pair.raise_for_status().json()["reason"] == "no_results"
    assert (await corpus.api.get("chat/history")).json() == []
    corpus.model.complete.assert_not_awaited()


async def test_agent_multihop_follows_reference_and_logs_only_counts(corpus: Corpus) -> None:
    project = "Проект «Орион» работает по приказу № 84721."
    policy = "Приказ № 84721. Срок хранения отчётов составляет 63 дня."
    async with corpus.factory.begin() as session:
        for hit, text in zip(corpus.hits[:2], (project, policy), strict=True):
            chunk = await session.get(DocumentChunk, hit.id)
            assert chunk
            chunk.content = text
            chunk.end_offset = len(text)

    corpus.model.plan = AsyncMock(
        side_effect=[
            planned("search_documents", query="Орион"),
            planned("search_documents", query="84721"),
            Plan(None, Usage(prompt_tokens=7, completion_tokens=1)),
        ]
    )
    claims = [
        {"source": i, "text": text, "quote": text} for i, text in enumerate((project, policy), 1)
    ]
    corpus.model.complete.return_value = Generation(
        json.dumps({"claims": claims, "has_conflict": False}), "stop", 100, 30
    )
    with patch("docwatcher.rag.service.logger.info") as log:
        response = await corpus.api.post(
            "chat/completions",
            json={
                "question": "Номер приказа проекта Орион и срок хранения?",
                "agentic": True,
                "mode": "keyword",
                "top_k": 2,
            },
        )
    body = response.raise_for_status().json()
    assert [s["quote"] for s in body["sources"]] == [project, policy]
    intermediate = corpus.model.plan.await_args_list[1].args[0][-1]["content"]
    assert "84721" in intermediate and "63 дня" not in intermediate
    raw = log.call_args.args[0]
    assert all(value not in raw for value in ("Орион", "84721", "policy.pdf", "63 дня"))
    event = json.loads(raw)
    assert event["tools"] == ["search_documents", "search_documents"]
    assert event["useful_tool_calls"] == 2 and not event["fallback_search"]
    assert event["agent_stop_reason"] == "model_stop"
    assert (event["planner_prompt_tokens"], event["planner_completion_tokens"]) == (17, 5)
    assert (event["generation_prompt_tokens"], event["generation_completion_tokens"]) == (100, 30)
    assert (await corpus.api.get("chat/history")).json()[0]["response"] == body
