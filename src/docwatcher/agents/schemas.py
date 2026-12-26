from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from docwatcher.schemas.rag import QueryText

Reference = Annotated[int, Field(ge=1, le=100)]


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DocumentArgs(Empty):
    document: Reference


class SearchArgs(Empty):
    query: QueryText
    document: Reference | None = None


class RelatedArgs(Empty):
    chunk: Reference
