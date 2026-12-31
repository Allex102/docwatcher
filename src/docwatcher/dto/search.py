from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

ScoreType = Literal["cosine", "keyword", "rrf", "rerank", "adjacent", "document"]


class Source(BaseModel):
    """Метаданные источника информации."""

    document_id: UUID = Field(
        description="Идентификатор документа",
    )
    version: int = Field(
        ge=1,
        description="Номер версии документа",
    )
    filename: str = Field(
        description="Имя исходного файла",
    )
    chunk_id: UUID = Field(
        description="Идентификатор фрагмента",
    )
    chunk_index: int = Field(
        ge=0,
        description="Порядковый номер фрагмента",
    )
    page_number: int | None = Field(
        default=None,
        ge=1,
        description="Номер страницы документа",
    )
    start_offset: int = Field(
        ge=0,
        description="Начальная позиция фрагмента в тексте",
    )
    end_offset: int = Field(
        gt=0,
        description="Конечная позиция фрагмента в тексте",
    )
    score_type: ScoreType = Field(default="cosine", description="Метод расчёта итоговой оценки")
    score: FiniteFloat = Field(
        description="Оценка релевантности фрагмента",
    )


class Filters(BaseModel):
    """Параметры фильтрации и ограничения поиска."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["semantic", "keyword", "hybrid"] = "semantic"
    rerank: bool = Field(default=False, strict=True, description="Повторно ранжировать на CPU")
    filename: str | None = Field(default=None, min_length=1, max_length=255, pattern=r"^[^\x00]+$")
    page_from: int | None = Field(default=None, ge=1, le=5000)
    page_to: int | None = Field(default=None, ge=1, le=5000)
    document_id: UUID | None = Field(
        default=None,
        description="Ограничить поиск конкретным документом",
    )
    format: Literal["pdf", "docx", "txt"] | None = Field(
        default=None,
        description="Формат исходного документа",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Максимальное количество найденных фрагментов",
    )
    min_score: FiniteFloat | None = Field(
        default=None,
        ge=-1,
        le=1,
        description="Порог косинусного сходства только для векторной части поиска",
    )

    @model_validator(mode="after")
    def check_filters(self) -> Self:
        if self.page_from and self.page_to and self.page_from > self.page_to:
            raise ValueError("page_from must not exceed page_to")
        if (self.page_from or self.page_to) and self.format not in (None, "pdf"):
            raise ValueError("Page filters require PDF")
        if self.filename is not None and not self.filename.strip():
            raise ValueError("Empty filename")
        if self.mode == "keyword" and self.min_score is not None:
            raise ValueError("min_score only applies to vector search")
        return self


QueryText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$"),
]

VersionNumber = Annotated[int, Field(strict=True, ge=1, le=2147483647)]

CitationIssue = Literal[
    "source_out_of_range", "quote_not_found", "embedded_reference", "unsupported_conflict"
]

RefusalReason = Literal[
    "no_results",
    "context_limit",
    "generation_limit",
    "invalid_response",
    "insufficient_evidence",
    "invalid_citation",
    "numeric_mismatch",
]


class Passage(Source):
    content: str


class Citation(Source):
    quote: str = Field(min_length=1, max_length=512)


class Answer(BaseModel):
    answer: str
    sources: list[Citation]
    citation_issue: CitationIssue | None = None
    reason: RefusalReason | None = None
    has_conflict: bool = False
    insufficient_context: bool


class Payload(BaseModel):
    run_id: UUID
    version_id: UUID
    content_hash: str


class Hit(BaseModel):
    id: UUID
    score: FiniteFloat
    score_type: ScoreType = "cosine"
    payload: Payload


class Search(Filters):
    """Запрос на поиск по документам."""

    query: QueryText = Field(
        description="Текст поискового запроса",
    )


class Question(Filters):
    """Запрос на генерацию ответа по документам."""

    document_ids: tuple[UUID, ...] | None = Field(
        default=None,
        min_length=1,
        max_length=5,
        description="Ограничить чат выбранными документами. Вместо document_id.",
    )
    reply_to: UUID | None = Field(
        default=None, description="Продолжить свой доступный диалог с указанного ответа"
    )
    agentic: bool = Field(
        default=False, strict=True, description="Разрешить поиск в несколько шагов"
    )
    compare_versions: tuple[VersionNumber, VersionNumber] | None = Field(
        default=None, description="Две версии указанного документа для сравнения"
    )
    summarize: bool = Field(
        default=False, strict=True, description="Краткая выжимка выбранных документов целиком"
    )
    extractive: bool = Field(
        default=False, strict=True, description="Вернуть только дословные цитаты"
    )
    question: QueryText = Field(
        description="Вопрос пользователя",
    )

    @model_validator(mode="after")
    def check_task(self) -> Self:
        if self.document_ids and (
            self.document_id is not None or len(set(self.document_ids)) != len(self.document_ids)
        ):
            raise ValueError("Use either document_id or distinct document_ids")
        if self.summarize and (
            not self.whole_document or self.extractive or self.reply_to is not None
        ):
            raise ValueError("Summary requires full documents without history or extracts")
        if self.compare_versions is not None:
            if not self.agentic or self.document_id is None:
                raise ValueError("compare_versions requires agentic and document_id")
            if self.top_k < 2 or self.compare_versions[0] >= self.compare_versions[1]:
                raise ValueError("Use two increasing version numbers and top_k >= 2")
        return self

    @property
    def whole_document(self) -> bool:
        return (
            (self.document_id is not None or self.document_ids is not None)
            and self.compare_versions is None
            and self.page_from is None
            and self.page_to is None
            and self.min_score is None
        )


class HistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    reply_to: UUID | None = None
    question: str
    response: Answer


class Rank(BaseModel):
    index: int = Field(strict=True, ge=0)
    score: FiniteFloat = Field(strict=True, ge=0, le=1)
