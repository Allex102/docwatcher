"""Evaluate retrieval separately from the eight Altair chat scenarios."""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from statistics import mean
from time import perf_counter
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from docwatcher.config import Settings
from docwatcher.dto import Result
from docwatcher.main import create_app
from docwatcher.models import Membership, Tenant, User
from docwatcher.schemas import Answer, Passage
from tests.rag_quality import CASES, DOCUMENTS, evaluate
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
    logger = logging.getLogger("docwatcher.requests.rag")
    async with quality_api(config) as (api, cleanup):
        caplog.set_level(logging.INFO, logger=logger.name)
        logger.addHandler(caplog.handler)
        cleanup.callback(logger.removeHandler, caplog.handler)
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
            if not agentic:
                result = await api.post("/search", json={"query": case.question, **filters})
                hits.extend(Passage.model_validate(p) for p in result.raise_for_status().json())
                assert all(p.score_type == ("rerank" if advanced else "cosine") for p in hits)
            expected = {ids[name] for name in case.expected}
            caplog.clear()
            result = await api.post(
                "/chat/completions", json={"question": case.question, "agentic": agentic, **filters}
            )
            answer = Answer.model_validate(result.raise_for_status().json())
            (event,) = (json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name)
            assert event["has_conflict"] == answer.has_conflict
            assert event["agentic"] == agentic
            if agentic:
                assert 1 <= event["tool_calls"] <= 3
                assert all(p.score_type in {"rerank", "adjacent"} for p in hits)
                tool_calls.append(event["tool_calls"])
                fallbacks += int(event.get("fallback_search", 0))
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
                print(f"{case.name:12} {timings[-1]:5} ms  {', '.join(errors) or 'OK'}")
                if agentic:
                    print(f"  tools={event['tools']}  agent_ms={event['agent_ms']:.0f}")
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
        print(f"retrieval_ms={mean(retrieval_ms):.0f}  generation_ms={mean(timings):.0f} (mean)")
        print("  ".join(f"{key}={sum(v)}/{len(v)}" for key, v in scores.items()))
        if agentic:
            print(f"tool_calls={mean(tool_calls):.2f} (mean)  fallback={fallbacks}/{len(CASES)}")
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
