from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from docwatcher.dto.search import CitationIssue, RefusalReason

from .base_rag import Source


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
    citation_issue: CitationIssue | None = Field(
        default=None, description="Причина отклонения цитаты"
    )
    reason: RefusalReason | None = Field(default=None, description="Причина отказа от ответа")
    has_conflict: bool = Field(
        default=False,
        description="В ответе приведены противоречащие друг другу сведения из разных документов",
    )
    insufficient_context: bool = Field(
        description="Не удалось сформировать проверенный ответ",
    )


class HistoryItem(BaseModel):
    """Запись истории вопросов и ответов пользователя."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Идентификатор записи")
    created_at: datetime = Field(description="Дата и время создания")
    reply_to: UUID | None = None
    question: str = Field(description="Вопрос пользователя")
    response: Answer = Field(description="Сохранённый ответ с цитатами")


class ChatProgress(BaseModel):
    type: Literal["progress"] = "progress"
    stage: str
    count: int


class ChatResult(BaseModel):
    type: Literal["answer"] = "answer"
    turn_id: UUID
    response: Answer


class ChatError(BaseModel):
    type: Literal["error"] = "error"
    status: int
    code: str
    request_id: str
