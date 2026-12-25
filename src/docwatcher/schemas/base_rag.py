from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat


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
    score: FiniteFloat = Field(
        description="Оценка релевантности фрагмента",
    )
    download_url: str = Field(
        description="Относительный URL для скачивания версии документа",
    )


class Filters(BaseModel):
    """Параметры фильтрации и ограничения семантического поиска."""

    model_config = ConfigDict(extra="forbid")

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
        description="Минимальная оценка косинусного сходства",
    )
