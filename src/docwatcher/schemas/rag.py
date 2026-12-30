from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from docwatcher.dto.search import RefusalReason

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
    question: str = Field(description="Вопрос пользователя")
    response: Answer = Field(description="Сохранённый ответ с цитатами")
