from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from docwatcher.dto.search import Filters, QueryText, Question, RefusalReason

Grading = Literal["lexical", "llm"]
Label = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")]
Score = Annotated[float, Field(ge=0, le=1)]


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Label
    question: QueryText
    relevant_document_ids: list[UUID] = Field(
        max_length=20, description="Эталонные документы. Пустой список означает ожидаемый отказ."
    )
    reference_answer: QueryText | None = Field(
        None, description="Эталон для сравнения. Обязателен при наличии ожидаемых источников."
    )
    expect_conflict: bool = Field(False, strict=True)

    @model_validator(mode="after")
    def check_reference(self) -> Self:
        ids = self.relevant_document_ids
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate reference documents")
        if bool(ids) != bool(self.reference_answer):
            raise ValueError("Supply both reference answer and documents, or neither for refusal")
        if self.expect_conflict and len(ids) < 2:
            raise ValueError("A conflict needs at least two documents")
        return self


class EvaluationOptions(Filters):
    agentic: bool = Field(False, strict=True)
    extractive: bool = Field(False, strict=True)

    def question(self, text: str) -> Question:
        # Only the query and search settings can reach the planner and generator.
        return Question(question=text, **self.model_dump())


class EvaluationBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset: Label
    grading: Grading = Field(
        "lexical",
        description="Сопоставление слов или дополнительная оценка утверждений локальной LLM",
    )
    options: EvaluationOptions = Field(
        default_factory=EvaluationOptions, description="Единые параметры RAG для всех вопросов"
    )
    cases: list[EvaluationCase] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_cases(self) -> Self:
        if len({c.name for c in self.cases}) != len(self.cases):
            raise ValueError("Each case needs a unique name")
        if self.options.document_id and any(
            doc != self.options.document_id for c in self.cases for doc in c.relevant_document_ids
        ):
            raise ValueError("Reference outside the document filter")
        return self


class Metrics(BaseModel):
    """Null denotes a metric with no applicable examples."""

    recall_at_k: Score | None = None
    precision_at_k: Score | None = None
    mrr_at_k: Score | None = None
    ndcg_at_k: Score | None = None
    context_precision: Score | None = None
    context_recall: Score | None = None
    reference_f1: Score | None = None
    faithfulness: Score | None = None
    answer_relevancy: Score | None = None
    refusal_accuracy: Score | None = None
    conflict_accuracy: Score


class CaseResult(BaseModel):
    name: Label
    metrics: Metrics
    reason: RefusalReason | None
    elapsed_ms: int
    grading_ms: int


class Report(BaseModel):
    dataset: Label
    grading: Grading
    version: str
    llm_model: str
    llm_context_size: int
    llm_max_tokens: int
    reranker_model: str | None
    embedding_model: str
    mode: str
    top_k: int
    min_score: float | None
    rerank: bool
    agentic: bool
    extractive: bool
    metrics: Metrics
    cases: list[CaseResult]


class EvaluationResult(Report):
    id: UUID
    created_at: datetime
