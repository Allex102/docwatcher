"""Cross-encoder ranking contract and candidate limit."""

from typing import Protocol

from docwatcher.dto import Result
from docwatcher.dto.search import Hit

MAX_CANDIDATES = 32


class Reranker(Protocol):
    async def rank(self, query: str, results: list[Result]) -> list[Hit]: ...
