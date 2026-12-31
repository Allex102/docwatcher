"""Deterministic, local diagnostics for retrieval and cited answers."""

import re
from collections.abc import Hashable, Iterable
from dataclasses import dataclass
from itertools import islice
from math import log2
from statistics import mean
from unicodedata import normalize

from docwatcher.dto.rag import RAGRun
from docwatcher.dto.search import Answer
from docwatcher.rag.citations import durations, facts

from .dto import EvaluationCase, Metrics


@dataclass(frozen=True)
class Scores:
    recall: float
    precision: float
    reciprocal_rank: float
    ndcg: float


def score_at_k[K: Hashable](ranked: Iterable[K], relevant: set[K], k: int) -> Scores:
    """A repeated source consumes a position but cannot earn relevance twice."""
    if k < 1 or not relevant:
        raise ValueError("Expected positive k and known sources")
    seen: set[K] = set()
    ranks = []
    for rank, source in enumerate(islice(ranked, k), 1):
        if source in relevant and source not in seen:
            seen.add(source)
            ranks.append(rank)
    ideal = sum(1 / log2(r + 1) for r in range(1, min(len(relevant), k) + 1))
    return Scores(
        recall=len(ranks) / len(relevant),
        precision=len(ranks) / k,
        reciprocal_rank=1 / ranks[0] if ranks else 0,
        ndcg=sum(1 / log2(r + 1) for r in ranks) / ideal,
    )


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"\w+|%", normalize("NFKC", text).casefold()))


def answer_claims(answer: Answer) -> list[str]:
    text = answer.answer
    if answer.has_conflict:
        text = text.partition("\n")[2].rpartition("\n")[0]
    return re.findall(r"(.+?) \[\d+\](?:\n|$)", text, flags=re.DOTALL)


def _support(run: RAGRun, claims: list[str]) -> float:
    """Lexical support by the exact cited slice. This is not an entailment model."""
    sources = run.answer.sources
    if not sources or len(claims) != len(sources):
        return 0
    context = {(p.document_id, p.version, p.chunk_id): p.content for p in run.context}
    support = 0.0
    for claim, source in zip(claims, sources, strict=True):
        content = context.get((source.document_id, source.version, source.chunk_id), "")
        if (
            source.quote not in content
            or not facts(claim) <= facts(source.quote)
            or not durations(claim) <= durations(source.quote)
        ):
            continue
        words = _tokens(claim)
        if words:
            support += len(words & _tokens(source.quote)) / len(words)
    return support / len(sources)


def evaluate(case: EvaluationCase, run: RAGRun, k: int) -> Metrics:
    answer = run.answer
    conflict = float(answer.has_conflict == case.expect_conflict)
    relevant = set(case.relevant_document_ids)
    if not relevant:
        refused = (
            answer.insufficient_context
            and answer.reason in {"no_results", "insufficient_evidence"}
            and not answer.sources
        )
        return Metrics(refusal_accuracy=float(refused), conflict_accuracy=conflict)

    ranking = score_at_k((r.passage.document_id for r in run.ranked), relevant, k)
    context = {p.document_id for p in run.context}
    matched = len(context & relevant)
    claims = [] if answer.insufficient_context else answer_claims(answer)
    actual = _tokens(" ".join(claims))
    reference = _tokens(case.reference_answer or "")
    f1 = 2 * len(actual & reference) / max(1, len(actual) + len(reference))
    return Metrics(
        recall_at_k=ranking.recall,
        precision_at_k=ranking.precision,
        mrr_at_k=ranking.reciprocal_rank,
        ndcg_at_k=ranking.ndcg,
        context_precision=matched / len(context) if context else 0,
        context_recall=matched / len(relevant),
        faithfulness=_support(run, claims),
        reference_f1=f1,
        answer_relevancy=len(actual & (reference | _tokens(case.question))) / max(1, len(actual)),
        conflict_accuracy=conflict,
    )


def summarize(rows: list[Metrics]) -> Metrics:
    values = {}
    for key in Metrics.model_fields:
        samples = [v for row in rows if (v := getattr(row, key)) is not None]
        values[key] = mean(samples) if samples else None
    return Metrics.model_validate(values)
