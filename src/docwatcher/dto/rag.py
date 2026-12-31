from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from docwatcher.dto.search import Answer, CitationIssue, Hit, Passage
from docwatcher.llm.provider import Generation, TokenTotals

# Document, version, page and chunk index -> page offset and original text.
type Neighbors = Mapping[tuple[UUID, int, int | None, int], tuple[int, str]]


@dataclass
class Result:
    hit: Hit
    passage: Passage
    chunk_count: int = 1


@dataclass(frozen=True)
class RAGRun:
    """Keep the original ranking separate from the prompt after token budgeting."""

    answer: Answer
    ranked: list[Result]
    context: list[Passage]
    included: list[Result]
    turn_id: UUID | None = None


@dataclass
class GeneratedAnswer:
    answer: Answer
    context: list[Passage]
    generation: Generation | None = None
    review_status: str | None = None
    tokens: TokenTotals = field(default_factory=TokenTotals)
    retry_issue: CitationIssue | Literal["numeric_mismatch"] | None = None
