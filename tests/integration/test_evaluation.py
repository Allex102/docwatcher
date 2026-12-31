"""Authenticated evaluation against PostgreSQL, with deterministic inference."""

import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from docwatcher import __version__
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.provider import Generation
from docwatcher.models import DocumentChunk, EvaluationRun
from docwatcher.schemas.auth import TokenPair
from tests.support.jwt_api import accept, headers, invite
from tests.support.rag_corpus import Corpus

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Needs PostgreSQL"),
]

type Sharing = tuple[TokenPair, TokenPair, UUID, UUID]
RUN = "evaluation/run"
RESULTS = "evaluation/results"


def case(doc: UUID) -> dict[str, object]:
    return {
        "name": "days",
        "question": "отпуск",
        "reference_answer": "Отпуск на 37 календарных дней.",
        "relevant_document_ids": [str(doc)],
    }


async def test_batch_and_private_history(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, _ = sharing
    api, auth = corpus.api, headers(owner)
    data = {
        "dataset": "policy-v1",
        "options": {"mode": "keyword", "top_k": 2, "extractive": True},
        "cases": [
            case(policy),
            {"name": "negative", "question": "космодром", "relevant_document_ids": []},
        ],
    }
    assert (await api.post(RUN, json=data)).status_code == 401
    assert (await api.get(RESULTS)).status_code == 401
    assert (await api.post(RUN, headers=headers(viewer), json=data)).status_code == 403
    assert (await api.get(RESULTS, headers=headers(viewer))).status_code == 403
    corpus.model.complete.assert_not_awaited()

    response = await api.post(RUN, headers=auth, json=data)
    assert response.status_code == 201, response.text
    report = response.json()
    assert response.headers["cache-control"] == "private, no-store"
    assert report["version"] == __version__
    assert report["mode"] == "keyword" and report["min_score"] is None
    assert report["metrics"] == {
        "recall_at_k": 1,
        "precision_at_k": 0.5,
        "mrr_at_k": 1,
        "ndcg_at_k": 1,
        "context_precision": 1,
        "context_recall": 1,
        "reference_f1": 1,
        "faithfulness": 1,
        "answer_relevancy": 1,
        "refusal_accuracy": 1,
        "conflict_accuracy": 1,
    }
    assert report["cases"][1]["reason"] == "no_results"
    assert report["cases"][1]["metrics"]["recall_at_k"] is None
    assert "37 календарных" not in response.text and str(policy) not in response.text
    assert (await api.get(RESULTS, headers=auth)).json() == [report]
    assert (await api.get(RESULTS + "?dataset=policy-v1", headers=auth)).json() == [report]
    assert (await api.get(RESULTS + "?dataset=other", headers=auth)).json() == []
    assert (await api.get(RESULTS + "?dataset=invalid!", headers=auth)).status_code == 422
    assert (await api.get(RESULTS + "?offset=1", headers=auth)).json() == []
    assert (await api.get(RESULTS + "?limit=0", headers=auth)).status_code == 422
    assert (await api.get("chat/history", headers=auth)).json() == []
    actions = (await api.get("admin/audit", headers=auth)).json()
    assert any(
        e["action"] == "evaluation.completed" and e["resource_id"] == report["id"] for e in actions
    )
    corpus.model.complete.assert_awaited_once()


async def test_references_are_private_and_not_in_prompt(corpus: Corpus, sharing: Sharing) -> None:
    owner, _, policy, order = sharing
    api = corpus.api
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    auth = headers(admin)
    data = {
        "dataset": "private",
        "cases": [{**case(policy), "reference_answer": "SECRET-REFERENCE"}],
    }
    assert (await api.post(RUN, headers=auth, json=data)).status_code == 404
    corpus.vector.search.assert_not_awaited()
    for doc in (policy, order):
        grant = f"documents/{doc}/acl/user/{admin.user_id}"
        assert (await api.put(grant, headers=headers(owner))).status_code == 204
    corpus.vector.search.return_value = corpus.hits
    result = await api.post(RUN, headers=auth, json=data)
    assert result.status_code == 201, result.text
    assert result.json()["metrics"]["context_precision"] == 0.5
    assert "SECRET-REFERENCE" not in str(corpus.model.complete.await_args)
    assert (await api.get(RESULTS, headers=headers(owner))).json() == []
    assert (await api.get(RESULTS, headers=auth)).json() == [result.json()]
    # Removing an uncited, non-reference document must hide the report too.
    assert (await api.delete(grant, headers=headers(owner))).status_code == 204
    assert (await api.get(RESULTS, headers=auth)).json() == []
    async with corpus.factory.begin() as db:
        row = (await db.scalars(select(EvaluationRun))).one()
        assert "SECRET-REFERENCE" not in str(row.report)
        assert set(row.documents) == {str(policy), str(order)}


async def test_invalid_or_failed_batch_is_atomic(corpus: Corpus, sharing: Sharing) -> None:
    owner, _, policy, _ = sharing
    api, auth = corpus.api, headers(owner)
    async with corpus.factory.begin() as db:
        hidden = await db.get(DocumentChunk, corpus.hits[2].id)
        assert hidden
        excluded = hidden.document_id
    data = {"dataset": "batch", "options": {"mode": "keyword"}}
    for ref, status in [(excluded, 404), (uuid4(), 404), (policy, 422)]:
        batch = {
            **data,
            "cases": [case(policy), {**case(ref), "name": "days" if status == 422 else "other"}],
        }
        assert (await api.post(RUN, headers=auth, json=batch)).status_code == status
    corpus.model.complete.assert_not_awaited()
    corpus.model.complete.side_effect = [corpus.model.complete.return_value, LLMUnavailable()]
    batch = {**data, "cases": [case(policy), {**case(policy), "name": "again"}]}
    assert (await api.post(RUN, headers=auth, json=batch)).status_code == 503
    assert (await api.get(RESULTS, headers=auth)).json() == []
    assert (await api.get("chat/history", headers=auth)).json() == []


async def test_context_change_during_evaluation(corpus: Corpus, sharing: Sharing) -> None:
    owner, _, policy, _ = sharing
    api = corpus.api
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    direct = f"documents/{policy}/acl/user/{admin.user_id}"
    assert (await api.put(direct, headers=headers(owner))).status_code == 204

    async def revoke(*args: object) -> Generation:
        assert (await api.delete(direct, headers=headers(owner))).status_code == 204
        return corpus.model.complete.return_value

    corpus.model.complete.side_effect = revoke
    data = {"dataset": "changed", "options": {"mode": "keyword"}, "cases": [case(policy)]}
    result = await api.post(RUN, headers=headers(admin), json=data)
    assert result.status_code == 409 and result.json()["code"] == "context_changed"
    async with corpus.factory.begin() as db:
        assert await db.scalar(select(EvaluationRun.id)) is None


@pytest.mark.parametrize(
    ("verdict", "status"),
    [
        ('{"supported":[false],"relevant":[true]}', 201),
        ('{"supported":[true,false],"relevant":[true]}', 503),
        ('{"supported":["true"],"relevant":[false]}', 503),
    ],
)
async def test_local_judge(corpus: Corpus, sharing: Sharing, verdict: str, status: int) -> None:
    owner, _, policy, _ = sharing
    data = {
        "dataset": "judge",
        "grading": "llm",
        "options": {"mode": "keyword"},
        "cases": [{**case(policy), "reference_answer": "SECRET-REFERENCE"}],
    }
    corpus.model.complete.side_effect = [
        corpus.model.complete.return_value,
        Generation(verdict, "stop"),
    ]
    response = await corpus.api.post(RUN, json=data, headers=headers(owner))
    assert response.status_code == status, response.text
    calls = corpus.model.complete.await_args_list
    assert len(calls) == 2 and "SECRET-REFERENCE" not in str(calls)
    assert "Можно отдыхать." in calls[-1].args[0][1]["content"]
    history = (await corpus.api.get(RESULTS, headers=headers(owner))).json()
    if status == 201:
        report = response.json()
        assert report["grading"] == "llm"
        assert report["metrics"]["faithfulness"] == 0
        assert report["metrics"]["answer_relevancy"] == 1
        assert report["metrics"]["reference_f1"] == 0
        assert history == [report]
    else:
        assert history == []


async def test_agentic_uses_tool_evidence_once_and_charges_per_case(
    corpus: Corpus, sharing: Sharing
) -> None:
    from unittest.mock import AsyncMock, patch

    from docwatcher.llm.contracts import Usage
    from docwatcher.llm.planner import Plan
    from docwatcher.middleware.limits import RateLimits
    from tests.support.rag_samples import tool_call

    owner, _, policy, _ = sharing
    data = {
        "dataset": "tools",
        "options": {"mode": "keyword", "rerank": True, "agentic": True},
        "cases": [case(policy), {**case(policy), "name": "again"}],
    }
    corpus.model.plan = AsyncMock(
        side_effect=[
            Plan(tool_call("search_documents", query="отпуск"), Usage()),
            Plan(None, Usage()),
        ]
        * 2
    )
    corpus.ranker.rank.return_value = [corpus.hits[0].model_copy(update={"score_type": "rerank"})]
    with patch.object(RateLimits, "check") as charge:
        response = await corpus.api.post(RUN, json=data, headers=headers(owner))
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["agentic"] and report["reranker_model"]
    assert report["metrics"]["recall_at_k"] == 1
    assert corpus.ranker.rank.await_count == 2
    assert [c.args[0] for c in charge.call_args_list] == ["api", "chat", "chat"]
    assert (await corpus.api.get("chat/history", headers=headers(owner))).json() == []


async def test_grading_budget_cannot_silently_change_method(
    corpus: Corpus, sharing: Sharing
) -> None:
    owner, _, policy, _ = sharing
    data = {
        "dataset": "budget",
        "options": {"mode": "keyword"},
        "grading": "llm",
        "cases": [case(policy)],
    }
    corpus.model.count_tokens.side_effect = [50, 999999]
    response = await corpus.api.post(RUN, json=data, headers=headers(owner))
    assert response.status_code == 422 and response.json()["code"] == "grading_context_limit"
    assert (await corpus.api.get(RESULTS, headers=headers(owner))).json() == []
    corpus.model.complete.assert_awaited_once()
