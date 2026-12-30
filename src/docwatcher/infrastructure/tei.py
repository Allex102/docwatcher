import asyncio
import json

import httpx
from pydantic import TypeAdapter

from docwatcher.dto import Result
from docwatcher.dto.search import Hit, Rank
from docwatcher.exceptions import SearchUnavailable
from docwatcher.indexing.embeddings import ModelMismatch, normalize
from docwatcher.rag.reranking import MAX_CANDIDATES


class TEI:
    def __init__(self, client: httpx.AsyncClient, model: str, revision: str):
        self.client = client
        self.version = f"{model}@{revision}"
        self.model = model
        self.revision = revision

    async def verify(self, *, probe: bool = False) -> None:
        info = (await self.client.get("/info")).raise_for_status().json()
        if (
            info["model_id"] != self.model
            or info["model_sha"] != self.revision
            or info["max_input_length"] != 512
            or info["model_type"]["embedding"]["pooling"] != "mean"
        ):
            raise ModelMismatch("Unexpected TEI model, revision, context or pooling")
        if probe:
            vectors = await self.encode(["passage: Проверка размерности"])
            if len(vectors) != 1:
                raise ModelMismatch("Unexpected probe response")
            normalize(vectors[0])

    async def encode(self, texts: list[str]) -> list[list[float]]:
        for attempt in range(3):
            try:
                response = await self.client.post(
                    "/embed", json={"inputs": texts, "truncate": False, "normalize": True}
                )
                if response.status_code == 413 and "tokens" in response.text:
                    return await self._split(texts)
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPStatusError, httpx.TransportError, json.JSONDecodeError) as exc:
                if attempt == 2 or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code < 500
                    and exc.response.status_code != 429
                ):
                    raise
                await asyncio.sleep(0.5 * 2**attempt)
        raise RuntimeError("Embedding retry limit reached")

    async def _split(self, texts: list[str]) -> list[list[float]]:
        """Isolate long inputs, preserving the prefix and all characters."""
        if len(texts) > 1:
            mid = len(texts) // 2
            return await self.encode(texts[:mid]) + await self.encode(texts[mid:])
        prefix, sep, body = texts[0].partition(": ")
        if not sep or len(body) < 2:
            raise ValueError("TEI rejected a minimal input")
        mid = len(body) // 2
        parts = [body[:mid], body[mid:]]
        vectors = await self.encode([prefix + sep + part for part in parts])
        left, right = map(normalize, vectors)
        return [
            normalize([a * mid + b * (len(body) - mid) for a, b in zip(left, right, strict=True)])
        ]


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
