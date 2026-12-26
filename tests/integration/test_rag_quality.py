"""Reproduce the eight Altair questions against the configured models and indexer."""

import asyncio
import json
import logging
import os
from contextlib import AsyncExitStack
from statistics import mean
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from docwatcher.config import Settings
from docwatcher.main import create_app
from docwatcher.models import Membership, Tenant, User
from docwatcher.schemas import Answer, Passage
from tests.rag_quality import CASES, DOCUMENTS, evaluate


async def upload(api: httpx.AsyncClient, cleanup: AsyncExitStack, name: str) -> UUID:
    response = await api.post("/documents", files={"file": (name, DOCUMENTS[name].encode())})
    doc = UUID(response.raise_for_status().json()["document_id"])
    path = f"/documents/{doc}"

    async def remove() -> None:
        (await api.delete(path)).raise_for_status()

    cleanup.push_async_callback(remove)
    async with asyncio.timeout(150):
        while True:
            version = (await api.get(path)).raise_for_status().json()["versions"][0]
            assert version["status"] != "failed", version
            if version["status"] == "indexed":
                return doc
            await asyncio.sleep(0.5)


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_LLM_TESTS") != "1", reason="Requires the complete RAG stack")
@pytest.mark.parametrize(
    "advanced",
    [False, True] if os.getenv("RUN_RERANK_TESTS") == "1" else [False],
    ids=lambda enabled: "advanced" if enabled else "semantic",
)
async def test_rag_quality(
    advanced: bool, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    config = Settings()
    mode = "hybrid" if advanced else "semantic"
    filters = {"top_k": 5, "mode": mode, "rerank": advanced}
    with capsys.disabled():
        print(
            f"\n{mode} rerank={advanced} {config.llm_model}  context={config.llm_context_size}  min_score={config.rag_min_score}"
        )
    assert config.app_env == "testing"
    app = create_app(config)
    tenant, user = uuid4(), uuid4()
    ids: dict[str, UUID] = {}
    recalls: list[float] = []
    precisions: list[float] = []
    reciprocal_ranks: list[float] = []
    retrieval_ms: list[int] = []
    timings: list[int] = []
    failures = []
    scores: dict[str, list[bool]] = {}
    logger = logging.getLogger("docwatcher.requests.rag")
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
        caplog.set_level(logging.INFO, logger=logger.name)
        logger.addHandler(caplog.handler)
        cleanup.callback(logger.removeHandler, caplog.handler)
        for name in ("vacation.txt", "bonus.txt", "security.txt"):
            ids[name] = await upload(api, cleanup, name)

        for case in CASES:
            # Add injection and conflict only when their scenarios start.
            for name in case.expected:
                if name not in ids:
                    ids[name] = await upload(api, cleanup, name)
            result = await api.post("/search", json={"query": case.question, **filters})
            hits = [Passage.model_validate(p) for p in result.raise_for_status().json()]
            assert all(p.score_type == ("rerank" if advanced else "cosine") for p in hits)
            expected = {ids[name] for name in case.expected}
            found = expected.intersection(p.document_id for p in hits)
            if expected:
                recalls.append(len(found) / len(expected))
                precisions.append(len(found) / 5)
                reciprocal_ranks.append(
                    next(
                        (
                            1 / rank
                            for rank, hit in enumerate(hits, 1)
                            if hit.document_id in expected
                        ),
                        0.0,
                    )
                )
            caplog.clear()
            result = await api.post(
                "/chat/completions", json={"question": case.question, **filters}
            )
            answer = Answer.model_validate(result.raise_for_status().json())
            (event,) = (json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name)
            assert event["has_conflict"] == answer.has_conflict
            retrieval_ms.append(event["retrieval_ms"])
            timings.append(event["generation_ms"])
            checks = evaluate(case, ids, hits, answer)
            if expected:
                checks["retrieval"] = found == expected
            history = (await api.get("/chat/history?limit=1")).raise_for_status().json()
            checks["history"] = history[0]["response"] == result.json()
            for key, passed in checks.items():
                scores.setdefault(key, []).append(passed)
            errors = [key for key, passed in checks.items() if not passed]
            if errors:
                failures.append((case.name, errors, answer.reason, answer.answer))
            with capsys.disabled():
                print(f"{case.name:12} {timings[-1]:5} ms  {', '.join(errors) or 'OK'}")
    with capsys.disabled():
        print(
            f"Recall@5={mean(recalls):.1%}  Precision@5={mean(precisions):.1%}  MRR@5={mean(reciprocal_ranks):.3f}"
        )
        print(f"retrieval_ms={mean(retrieval_ms):.0f}  generation_ms={mean(timings):.0f} (mean)")
        print("  ".join(f"{key}={sum(v)}/{len(v)}" for key, v in scores.items()))
    assert not failures, failures
