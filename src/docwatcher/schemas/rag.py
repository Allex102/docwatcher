from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from .base_rag import Filters, Source


class Passage(Source):
    """Фрагмент документа, найденный при семантическом поиске."""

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
    payload: Payload


@dataclass
class Result:
    hit: Hit
    passage: Passage


class Search(Filters):
    """Запрос на семантический поиск по документам."""

    model_config = ConfigDict(str_strip_whitespace=True)

    query: str = Field(
        min_length=1,
        max_length=2000,
        description="Текст поискового запроса",
    )


class Question(Filters):
    """Запрос на генерацию ответа по документам."""

    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(
        min_length=1,
        max_length=2000,
        description="Вопрос пользователя",
    )


class HistoryItem(BaseModel):
    """Запись истории вопросов и ответов пользователя."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(description="Идентификатор записи")
    created_at: datetime = Field(description="Дата и время создания")
    question: str = Field(description="Вопрос пользователя")
    response: Answer = Field(description="Сохранённый ответ с цитатами")
