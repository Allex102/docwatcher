"""Bounded local cross-encoder inference via the TEI rerank API."""

import asyncio
from typing import Protocol

import httpx
from pydantic import BaseModel, Field, FiniteFloat, TypeAdapter

from docwatcher.dto import Result
from docwatcher.exceptions import SearchUnavailable
from docwatcher.schemas import Hit

MAX_CANDIDATES = 32


class Reranker(Protocol):
    async def rank(self, query: str, results: list[Result]) -> list[Hit]: ...


class Rank(BaseModel):
    index: int = Field(strict=True, ge=0)
    score: FiniteFloat = Field(strict=True, ge=0, le=1)


_ranks = TypeAdapter(list[Rank])


class TEIReranker:
    def __init__(self, client: httpx.AsyncClient, timeout: int):
        self.client = client
        self.timeout = timeout
        self.slot = asyncio.Semaphore(1)

    async def rank(self, query: str, results: list[Result]) -> list[Hit]:
        if not results:
            return []
        if len(results) > MAX_CANDIDATES:
            raise ValueError("Too many rerank candidates")
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                response = await self.client.post(
                    "/rerank",
                    json={
                        "query": query,
                        "texts": [result.passage.content for result in results],
                        "truncate": True,
                        "raw_scores": False,
                    },
                )
            ranks = _ranks.validate_json(response.raise_for_status().content)
            if sorted(r.index for r in ranks) != list(range(len(results))):
                raise ValueError("Expected a complete permutation of candidate indices")
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise SearchUnavailable from exc
        return [
            results[row.index].hit.model_copy(update={"score": row.score, "score_type": "rerank"})
            for row in sorted(ranks, key=lambda row: (-row.score, row.index))
        ]
