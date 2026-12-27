from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

ScoreType = Literal["cosine", "keyword", "rrf", "rerank", "adjacent"]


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
    download_url: str = Field(
        description="Относительный URL для скачивания версии документа",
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
