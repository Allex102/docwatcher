"""Evaluate retrieval separately from the eight Altair chat scenarios."""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from statistics import mean
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from docwatcher.agents.enums import AgentVars
from docwatcher.config import Settings
from docwatcher.dto import Result
from docwatcher.main import create_app
from docwatcher.models import Membership, Tenant, User
from docwatcher.schemas import Answer, Passage
from tests.rag_quality import CASES, DOCUMENTS, evaluate, latency
from tests.retrieval_quality import QUERIES, Scores, corpus, report, score_at_five


async def upload(api: httpx.AsyncClient, cleanup: AsyncExitStack, name: str, data: bytes) -> UUID:
    response = await api.post("/documents", files={"file": (name, data)})
    doc = UUID(response.raise_for_status().json()["document_id"])
    path = f"/documents/{doc}"

    async def remove() -> None:
        (await api.delete(path)).raise_for_status()

    cleanup.push_async_callback(remove)
    return doc


async def wait_indexed(api: httpx.AsyncClient, doc: UUID) -> None:
    path = f"/documents/{doc}"
    async with asyncio.timeout(150):
        while True:
            version = (await api.get(path)).raise_for_status().json()["versions"][0]
            assert version["status"] != "failed", version
            if version["status"] == "indexed":
                return
            await asyncio.sleep(0.5)


@asynccontextmanager
async def quality_api(config: Settings) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncExitStack]]:
    assert config.app_env == "testing"
    app = create_app(config)
    tenant, user = uuid4(), uuid4()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test/api/v1/",
            headers={"X-Tenant-ID": str(tenant), "X-User-ID": str(user)},
        ) as api,
        AsyncExitStack() as cleanup,
    ):
        factory = app.state.session_factory
        async with factory.begin() as session:
            session.add(Tenant(id=tenant, name="RAG quality"))
            session.add(User(id=user, email=f"{user}@example.org", password_hash="!"))
            await session.flush()
            session.add(Membership(tenant_id=tenant, user_id=user, role="owner"))

        async def remove_account() -> None:
            async with factory.begin() as session:
                await session.execute(delete(Membership).where(Membership.tenant_id == tenant))
                await session.execute(delete(User).where(User.id == user))
                await session.execute(delete(Tenant).where(Tenant.id == tenant))

        cleanup.push_async_callback(remove_account)
        yield api, cleanup


def capture_rag_events(caplog: pytest.LogCaptureFixture, cleanup: AsyncExitStack) -> None:
    logger = logging.getLogger("docwatcher.requests.rag")
    caplog.set_level(logging.INFO, logger=logger.name)
    logger.addHandler(caplog.handler)
    cleanup.callback(logger.removeHandler, caplog.handler)


def rag_event(caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    (event,) = (
        json.loads(r.getMessage()) for r in caplog.records if r.name == "docwatcher.requests.rag"
    )
    assert event["event"] == "rag_completed"
    return event


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_LLM_TESTS") != "1", reason="Requires the complete RAG stack")
@pytest.mark.parametrize(
    "profile",
    ["semantic"]
    + (["advanced"] if os.getenv("RUN_RERANK_TESTS") == "1" else [])
    + (["agentic"] if os.getenv("RUN_AGENT_TESTS") == "1" else []),
)
async def test_rag_quality(
    profile: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = Settings()
    advanced = profile != "semantic"
    agentic = profile == "agentic"
    hits: list[Passage] = []
    tool_calls: list[int] = []
    useful_calls: list[int] = []
    total_ms: list[int] = []
    tokens: dict[str, list[int | None]] = {
        f"{stage}_{kind}_tokens": []
        for stage in ("planner", "generation")
        for kind in ("prompt", "completion")
    }
    fallbacks = 0
    if agentic:
        # Measure what the graph really retrieved, including follow-up searches.
        from docwatcher.agents.tools import DocumentTools

        original = DocumentTools.evidence

        async def capture(tools: DocumentTools) -> list[Result]:
            results = await original(tools)
            hits[:] = [r.passage for r in results]
            return results

        monkeypatch.setattr(DocumentTools, "evidence", capture)

    mode = "hybrid" if advanced else "semantic"
    filters = {"top_k": 5, "mode": mode, "rerank": advanced}
    with capsys.disabled():
        print(
            f"\n{mode} rerank={advanced} agentic={agentic} {config.llm_model}  context={config.llm_context_size}  min_score={config.rag_min_score}"
        )
    ids: dict[str, UUID] = {}
    ranking: list[Scores] = []
    retrieval_ms: list[int] = []
    timings: list[int] = []
    failures = []
    scores: dict[str, list[bool]] = {}
    async with quality_api(config) as (api, cleanup):
        capture_rag_events(caplog, cleanup)
        for name in ("vacation.txt", "bonus.txt", "security.txt"):
            ids[name] = await upload(api, cleanup, name, DOCUMENTS[name].encode())

        for doc in ids.values():
            await wait_indexed(api, doc)

        for case in CASES:
            # Add injection and conflict only when their scenarios start.
            for name in case.expected:
                if name not in ids:
                    ids[name] = await upload(api, cleanup, name, DOCUMENTS[name].encode())
                    await wait_indexed(api, ids[name])
            hits.clear()
            expected = {ids[name] for name in case.expected}
            caplog.clear()
            result = await api.post(
                "/chat/completions", json={"question": case.question, "agentic": agentic, **filters}
            )
            answer = Answer.model_validate(result.raise_for_status().json())
            event = rag_event(caplog)
            assert event["has_conflict"] == answer.has_conflict
            assert event["agentic"] == agentic
            total_ms.append(event["total_ms"])
            for field, counts in tokens.items():
                counts.append(event[field])
            if agentic:
                assert 1 <= event["tool_calls"] <= AgentVars.MAX_CALLS
                assert 0 <= event["useful_tool_calls"] <= event["tool_calls"]
                assert event["agent_stop_reason"]
                useful_calls.append(event["useful_tool_calls"])
                assert all(p.score_type in {"rerank", "adjacent"} for p in hits)
                tool_calls.append(event["tool_calls"])
                fallbacks += int(event["fallback_search"])
            else:
                # Avoid warming the embedding cache for only the baseline chat.
                search = await api.post("/search", json={"query": case.question, **filters})
                hits.extend(Passage.model_validate(p) for p in search.raise_for_status().json())
                assert all(p.score_type == ("rerank" if advanced else "cosine") for p in hits)
            if expected:
                ranking.append(score_at_five((p.document_id for p in hits), expected))
            retrieval_ms.append(event["retrieval_ms"])
            timings.append(event["generation_ms"])
            checks = evaluate(case, ids, hits, answer)
            if expected:
                checks["retrieval"] = ranking[-1].recall == 1
            history = (await api.get("/chat/history?limit=1")).raise_for_status().json()
            checks["history"] = history[0]["response"] == result.json()
            for key, passed in checks.items():
                scores.setdefault(key, []).append(passed)
            errors = [key for key, passed in checks.items() if not passed]
            if errors:
                failures.append((case.name, errors, answer.reason, answer.answer))
            with capsys.disabled():
                print(f"{case.name:12} total={total_ms[-1]:5} ms  {', '.join(errors) or 'OK'}")
                if agentic:
                    print(
                        f"  tools={event['tools']}  useful={event['useful_tool_calls']}  "
                        f"stop={event['agent_stop_reason']}  fallback={event['fallback_search']}  "
                        f"agent_ms={event['agent_ms']:.0f}"
                    )
                if errors:
                    # Only the synthetic corpus is used here. Production logs omit answer text.
                    print(f"  expected={case.expected}  reason={answer.reason}")
                    print(
                        f"  search={[p.filename for p in hits]}  context_chunks={event['context_chunks']}"
                    )
                    if event["conflict_review"]:
                        print(f"  conflict_review={event['conflict_review']}")
                    print(f"  answer={answer.answer!r}")
                    for index, source in enumerate(answer.sources, 1):
                        print(f"  [{index}] {source.filename}: {source.quote!r}")
    with capsys.disabled():
        print(report(ranking))
        print(f"retrieval_ms  {latency(retrieval_ms)}")
        print(f"generation_ms {latency(timings)}")
        print(f"total_ms      {latency(total_ms)}")
        for field, counts in tokens.items():
            known = [count for count in counts if count is not None]
            print(f"{field}={sum(known) if len(known) == len(counts) else 'n/a'} (sum)")
        print("  ".join(f"{key}={sum(v)}/{len(v)}" for key, v in scores.items()))
        if agentic:
            print(
                f"tool_calls={mean(tool_calls):.2f} (mean)  "
                f"useful={sum(useful_calls)}/{sum(tool_calls)}  fallback={fallbacks}/{len(CASES)}"
            )
    assert not failures, failures
    if agentic:
        assert fallbacks < len(CASES), "No model-driven search on the entire benchmark"


@pytest.mark.postgres
@pytest.mark.skipif(
    os.getenv("RUN_VECTOR_TESTS") != "1" or os.getenv("RUN_RERANK_TESTS") != "1",
    reason="Requires vectors and advanced profiles",
)
async def test_advanced_retrieval_quality(capsys: pytest.CaptureFixture[str]) -> None:
    """Compare four strategies over exactly the same versions. No LLM calls."""
    config = Settings()
    async with quality_api(config) as (api, cleanup):
        ids = {name: await upload(api, cleanup, name, data) for name, data in corpus().items()}
        for doc in ids.values():
            await wait_indexed(api, doc)
        failures = []
        for mode, rerank, score_type in [
            ("semantic", False, "cosine"),
            ("keyword", False, "keyword"),
            ("hybrid", False, "rrf"),
            ("hybrid", True, "rerank"),
        ]:
            scores = []
            elapsed = []
            for question, relevant in QUERIES.items():
                started = perf_counter()
                response = await api.post(
                    "/search", json={"query": question, "mode": mode, "rerank": rerank, "top_k": 5}
                )
                elapsed.append((perf_counter() - started) * 1000)
                hits = [Passage.model_validate(p) for p in response.raise_for_status().json()]
                assert len(hits) <= 5
                assert all(
                    p.score_type == score_type and ids[p.filename] == p.document_id for p in hits
                )
                score = score_at_five(((p.filename, p.page_number) for p in hits), relevant)
                scores.append(score)
                if (
                    mode != "semantic"
                    and question in {"Приказ АЛТ-741", "OPS-402"}
                    and not score.recall
                ):
                    failures.append((mode, rerank, question))
            with capsys.disabled():
                print(f"\n{mode} rerank={rerank}  {report(scores)}  search_ms={mean(elapsed):.1f}")
            if not any(score.recall for score in scores):
                failures.append((mode, rerank, "no relevant sources"))
        assert not failures, failures


requires_agent = pytest.mark.skipif(
    any(
        os.getenv(flag) != "1" for flag in ("RUN_AGENT_TESTS", "RUN_LLM_TESTS", "RUN_RERANK_TESTS")
    ),
    reason="Requires the complete local agent stack",
)


@pytest.mark.postgres
@requires_agent
async def test_agent_multihop(caplog: pytest.LogCaptureFixture) -> None:
    """The project name only matches the first document. The second needs its order number."""
    project = "Проект «Орион» работает по приказу № 84721."
    policy = "Приказ № 84721. Срок хранения отчётов составляет 63 дня."
    async with quality_api(Settings()) as (api, cleanup):
        first = await upload(api, cleanup, "project.txt", project.encode())
        second = await upload(api, cleanup, "policy.txt", policy.encode())
        await wait_indexed(api, first)
        await wait_indexed(api, second)
        capture_rag_events(caplog, cleanup)
        response = await api.post(
            "/chat/completions",
            json={
                "question": (
                    "По какому номеру приказа работает проект «Орион» и сколько дней "
                    "хранятся отчёты по этому приказу? Сначала найди проект по слову "
                    "«Орион», затем найди приказ по его номеру отдельным запросом."
                ),
                "agentic": True,
                "mode": "keyword",
            },
        )
        answer = Answer.model_validate(response.raise_for_status().json())
        event = rag_event(caplog)
        assert not event["fallback_search"] and event["tools"].count("search_documents") >= 2, event
        assert event["useful_tool_calls"] >= 2, event
        assert not answer.has_conflict and not answer.insufficient_context, answer
        assert "84721" in answer.answer and "63 дня" in answer.answer, answer
        assert {s.document_id for s in answer.sources} == {first, second}, answer
        for doc, text, value in [(first, project, "84721"), (second, policy, "63 дня")]:
            assert any(
                s.document_id == doc and value in s.quote and s.quote in text
                for s in answer.sources
            ), answer


@pytest.mark.postgres
@requires_agent
async def test_agent_version_comparison(caplog: pytest.LogCaptureFixture) -> None:
    versions = {
        1: "Срок хранения отчётов проекта Лазурь составляет 47 дней.",
        2: "Срок хранения отчётов проекта Лазурь составляет 68 дней.",
    }
    async with quality_api(Settings()) as (api, cleanup):
        name = "retention.txt"
        doc = await upload(api, cleanup, name, versions[1].encode())
        await wait_indexed(api, doc)
        added = await api.post(
            f"/documents/{doc}/versions", files={"file": (name, versions[2].encode())}
        )
        assert added.status_code == 201, added.text
        await wait_indexed(api, doc)
        capture_rag_events(caplog, cleanup)
        response = await api.post(
            "/chat/completions",
            json={
                "question": "Сравни срок хранения отчётов проекта Лазурь в обеих редакциях.",
                "agentic": True,
                "document_id": str(doc),
                "compare_versions": [1, 2],
                "mode": "hybrid",
                "rerank": True,
                "min_score": -1,
                "top_k": 2,
            },
        )
        answer = Answer.model_validate(response.raise_for_status().json())
        event = rag_event(caplog)
        assert event["tools"] == ["compare_versions"] and not event["fallback_search"]
        assert event["planner_calls"] == 0 and event["useful_tool_calls"] == 1
        assert not answer.has_conflict and not answer.insufficient_context, answer
        assert {s.version for s in answer.sources} == {1, 2}, answer
        for version, value in [(1, "47 дней"), (2, "68 дней")]:
            assert any(
                s.document_id == doc
                and s.version == version
                and value in s.quote
                and s.quote in versions[version]
                for s in answer.sources
            ), answer
            assert any(
                line.startswith(f"Версия {version} — ") and value in line
                for line in answer.answer.splitlines()
            ), answer
        assert (await api.get("/chat/history?limit=1")).json()[0]["response"] == response.json()
