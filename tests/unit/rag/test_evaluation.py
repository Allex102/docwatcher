import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from docwatcher.dto.rag import RAGRun
from docwatcher.evaluation.dto import EvaluationBatch, EvaluationCase
from docwatcher.evaluation.metrics import evaluate, score_at_k, summarize
from docwatcher.rag.citations import abstain, validate_answer
from tests.support.rag_quality import DATASET, numbers
from tests.support.rag_samples import result


def test_dataset_can_be_bound_to_indexed_documents() -> None:
    ids = {filename: uuid4() for filename in DATASET.documents}
    batch = EvaluationBatch(dataset=DATASET.dataset, cases=[c.bind(ids) for c in DATASET.cases])
    assert len(batch.cases) == 8
    for case in DATASET.cases:
        assert numbers(case.reference_answer or "") == set(case.expected.values())
        for name, value in case.expected.items():
            assert value in numbers(DATASET.documents[name])


def test_rank_cutoff_and_empty_lists() -> None:
    scores = score_at_k(["x", "a", "a", "b"], {"a", "b"}, 3)
    assert scores.recall == scores.reciprocal_rank == 0.5
    assert scores.precision == 1 / 3
    assert score_at_k([], {"x"}, 1).ndcg == 0
    with pytest.raises(ValueError):
        score_at_k(["x"], {"x"}, 0)


def test_ranked_and_prompt_context_are_independent() -> None:
    first, second = result("Премия 23%."), result("Отпуск 37 дней.")
    case = EvaluationCase(
        name="vacation",
        question="Отпуск?",
        relevant_document_ids=[second.passage.document_id],
        reference_answer=second.passage.content,
    )
    text = first.passage.content
    raw = json.dumps(
        {"claims": [{"source": 1, "quote": text, "text": text}], "has_conflict": False}
    )
    answer = validate_answer(raw, [first.passage])
    run = RAGRun(answer, [first, second], [first.passage], [first])
    metrics = evaluate(case, run, 2)
    assert metrics.recall_at_k == 1 and metrics.mrr_at_k == 0.5
    assert metrics.context_recall == metrics.context_precision == 0
    assert metrics.faithfulness == 1 and metrics.answer_relevancy == 0
    assert metrics.refusal_accuracy is None
    answer.sources[0].quote = "Премия 10%."
    assert evaluate(case, run, 2).faithfulness == 0


def test_metrics_handle_conflicts_and_unanswered_cases() -> None:
    first, second = result("Отпуск 37 дней."), result("Отпуск 45 дней.")
    passages = [first.passage, second.passage]
    claims = [
        {"source": i, "quote": p.content, "text": p.content} for i, p in enumerate(passages, 1)
    ]
    answer = validate_answer(json.dumps({"claims": claims, "has_conflict": True}), passages)
    case = EvaluationCase(
        name="conflict",
        question="Отпуск?",
        relevant_document_ids=[p.document_id for p in passages],
        reference_answer="Отпуск 37 дней. Отпуск 45 дней.",
        expect_conflict=True,
    )
    negative = EvaluationCase(name="negative", question="Оклад?", relevant_document_ids=[])
    run = RAGRun(answer, [first, second], passages, [first, second])
    positive = evaluate(case, run, 5)
    assert positive.answer_relevancy == positive.faithfulness == positive.conflict_accuracy == 1
    assert evaluate(negative, run, 5).refusal_accuracy == 0
    refusal = RAGRun(abstain("no_results"), [], [], [])
    missing = evaluate(case, refusal, 5)
    assert missing.answer_relevancy == missing.faithfulness == missing.conflict_accuracy == 0
    refused = evaluate(negative, refusal, 5)
    bad = evaluate(negative, RAGRun(abstain("invalid_response"), [], [], []), 5)
    assert bad.refusal_accuracy == 0
    assert summarize([refused, bad]).recall_at_k is None
    average = summarize([positive, refused, bad])
    assert average.recall_at_k == 1 and average.refusal_accuracy == 0.5
    assert average.precision_at_k == 0.4


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_answer": " "},
        {"expect_conflict": True},
        {"name": "a\nb"},
        {"relevant_document_ids": []},
        {"extra": True},
    ],
)
def test_bad_example_rejected(changes: dict[str, object]) -> None:
    row = {
        "name": "q1",
        "question": "q",
        "relevant_document_ids": [uuid4()],
        "reference_answer": "a",
    }
    with pytest.raises(ValidationError):
        EvaluationCase.model_validate({**row, **changes})


def test_dataset_size_and_references_are_bounded() -> None:
    item: dict[str, object] = {
        "name": "q1",
        "question": "q",
        "relevant_document_ids": [],
        "reference_answer": None,
    }
    for size in (0, 9):
        with pytest.raises(ValidationError):
            EvaluationBatch.model_validate(
                {"dataset": "v1", "cases": [{**item, "name": str(i)} for i in range(size)]}
            )
    doc = uuid4()
    with pytest.raises(ValidationError):
        EvaluationCase.model_validate(
            {**item, "reference_answer": "a", "relevant_document_ids": [doc, doc]}
        )
