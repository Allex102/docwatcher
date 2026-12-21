from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Page:
    number: int | None
    text: str


@dataclass(frozen=True)
class Chunk:
    id: UUID
    index: int
    page: int | None
    start: int
    end: int
    content: str
    digest: str
