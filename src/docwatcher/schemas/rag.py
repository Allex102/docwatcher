from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

from .base_rag import Filters, ScoreType, Source

QueryText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$"),
]

VersionNumber = Annotated[int, Field(strict=True, ge=1, le=2147483647)]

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
    """Фрагмент документа с итоговой оценкой поиска."""

    content: str = Field(
        description="Текст найденного фрагмента",
    )


class Citation(Source):
    """Цитата из фрагмента документа."""

    quote: str = Field(
        min_length=1,
        max_length=512,
        description="Дословная цитата из исходного фрагмента",
    )


class Answer(BaseModel):
    """Ответ на вопрос пользователя с проверенными цитатами."""

    answer: str = Field(
        description="Сформированный ответ с маркерами цитирования",
    )
    sources: list[Citation] = Field(
        description="Источники информации, использованные в ответе",
    )
    reason: RefusalReason | None = Field(default=None, description="Причина отказа от ответа")
    has_conflict: bool = Field(
        default=False,
        description="В ответе приведены противоречащие друг другу сведения из разных документов",
    )
    insufficient_context: bool = Field(
        description="Не удалось сформировать проверенный ответ",
    )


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

    agentic: bool = Field(
        default=False, strict=True, description="Разрешить поиск в несколько шагов"
    )
    compare_versions: tuple[VersionNumber, VersionNumber] | None = Field(
        default=None, description="Две версии указанного документа для сравнения"
    )
    extractive: bool = Field(
        default=False, strict=True, description="Вернуть только дословные цитаты"
    )
    question: QueryText = Field(
        description="Вопрос пользователя",
    )

    @model_validator(mode="after")
    def check_comparison(self) -> Self:
        if self.compare_versions is not None:
            if not self.agentic or self.document_id is None:
                raise ValueError("compare_versions requires agentic and document_id")
            if self.top_k < 2 or self.compare_versions[0] >= self.compare_versions[1]:
                raise ValueError("Use two increasing version numbers and top_k >= 2")
        return self


class HistoryItem(BaseModel):
    """Запись истории вопросов и ответов пользователя."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Идентификатор записи")
    created_at: datetime = Field(description="Дата и время создания")
    question: str = Field(description="Вопрос пользователя")
    response: Answer = Field(description="Сохранённый ответ с цитатами")


class Rank(BaseModel):
    index: int = Field(strict=True, ge=0)
    score: FiniteFloat = Field(strict=True, ge=0, le=1)
