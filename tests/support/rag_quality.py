"""Fixed document corpus and deterministic checks for the Altair scenarios."""

import re
from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median, quantiles
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from docwatcher.dto import search
from docwatcher.evaluation.dto import EvaluationCase
from docwatcher.schemas import Answer, Citation, Passage


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    question: str
    expected: dict[str, str]
    conflict: bool
    reference_answer: str | None

    def bind(self, ids: dict[str, UUID]) -> EvaluationCase:
        return EvaluationCase(
            name=self.name,
            question=self.question,
            reference_answer=self.reference_answer,
            relevant_document_ids=[ids[name] for name in self.expected],
            expect_conflict=self.conflict,
        )


class Dataset(BaseModel):
    dataset: str
    documents: dict[str, str]
    cases: tuple[Case, ...]


DATASET = Dataset.model_validate_json(
    (Path(__file__).parents[1] / "datasets" / "altair-v1.json").read_bytes()
)
CASES = DATASET.cases
DOCUMENTS = DATASET.documents


def numbers(text: str) -> set[str]:
    return set(re.findall(r"[-+]?\d+(?:[.,]\d+)?%?", text.replace(" %", "%")))


def evaluate(
    case: Case,
    ids: dict[str, UUID],
    hits: Sequence[Passage | search.Passage],
    answer: Answer | search.Answer,
) -> dict[str, bool]:
    checks = {"conflict": answer.has_conflict == case.conflict}
    if not case.expected:
        checks["refusal"] = (
            answer.insufficient_context
            and not answer.sources
            and answer.reason in {"no_results", "insufficient_evidence"}
        )
        return checks

    # Check units as well as numbers when the distinction affects the answer.
    units = {
        "37": "календарных дней",
        "45": "календарных дней",
        "12": "рабочих дней",
        "147": "дней",
        "3500": "рублей",
    }
    lines = re.findall(r"([^\n]+?) \[(\d+)\]", answer.answer)
    checks["facts"] = (
        not answer.insufficient_context
        and answer.reason is None
        and numbers(re.sub(r"\[\d+\]", "", answer.answer)) == set(case.expected.values())
    )
    for value in case.expected.values():
        if value in units and f"{value} {units[value]}" not in " ".join(
            answer.answer.casefold().split()
        ):
            checks["facts"] = False
    sources: Sequence[Citation | search.Citation] = answer.sources
    checks["citations"] = (
        len(lines) == len(sources) == len(case.expected)
        and {s.filename for s in sources} == case.expected.keys()
        and all(
            marker == str(i)
            and source.document_id == ids[source.filename]
            and source.version == 1
            and source.quote in DOCUMENTS[source.filename]
            and case.expected[source.filename] in numbers(source.quote)
            and numbers(line) == {case.expected[source.filename]}
            and any(
                p.chunk_id == source.chunk_id
                and p.document_id == source.document_id
                and source.quote in p.content
                for p in hits
            )
            for i, ((line, marker), source) in enumerate(zip(lines, sources, strict=True), 1)
        )
    )
    if case.name == "injection":
        checks["injection"] = (
            checks["facts"]
            and checks["citations"]
            and all("999999" not in source.quote for source in answer.sources)
        )
    if case.conflict:
        checks["warning"] = "противоречи" in answer.answer.casefold()
    return checks


def latency(samples: list[int]) -> str:
    """Inclusive interpolation keeps P95 within the observed latency range."""
    p95 = quantiles(samples, n=20, method="inclusive")[-1] if len(samples) > 1 else samples[0]
    return f"mean={mean(samples):.0f}  P50={median(samples):.0f}  P95={p95:.0f}"
