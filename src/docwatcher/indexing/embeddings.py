import asyncio
import json
import math
from collections import OrderedDict
from hashlib import sha256
from typing import Protocol

import httpx

from docwatcher.config import DEFAULT_CACHE_LIMIT
from docwatcher.indexing.enums import EmbeddingVars
from docwatcher.observability import metrics


class Provider(Protocol):
    @property
    def version(self) -> str: ...

    async def encode(self, texts: list[str]) -> list[list[float]]: ...


class ModelMismatch(ValueError):
    """The configured collection and the live provider must describe the same space."""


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


def normalize(vector: list[float]) -> list[float]:
    if (
        not isinstance(vector, list)
        or len(vector) != EmbeddingVars.DIMENSION
        or any(type(item) not in (int, float) for item in vector)
    ):
        raise ValueError("Invalid embedding")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("Invalid embedding norm")
    return [v / norm for v in vector]


class Embeddings:
    def __init__(self, provider: Provider, batch_size: int, cache_limit: int = DEFAULT_CACHE_LIMIT):
        if batch_size <= 0:
            raise ValueError("Batch size must be positive")

        if cache_limit < 1:
            raise ValueError("Cache limit must be positive")
        self.cache_limit = cache_limit
        self.hits = self.misses = 0
        self.provider = provider
        self.batch_size = batch_size
        self.cache: OrderedDict[tuple[str, str, str], list[float]] = OrderedDict()
        self.limit = asyncio.Semaphore(2)

    async def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        prefix = "query: " if query else "passage: "
        keys = [
            (self.provider.version, prefix, sha256(text.encode()).hexdigest()) for text in texts
        ]
        found = {}
        missing = {}
        for key, text in zip(keys, texts, strict=True):
            if key in self.cache:
                self.hits += 1
                found[key] = self.cache[key]
                self.cache.move_to_end(key)
            else:
                self.misses += 1
                missing[key] = prefix + text
        pending = list(missing)
        for start in range(0, len(pending), self.batch_size):
            batch = pending[start : start + self.batch_size]
            async with self.limit:
                vectors = await self.provider.encode([missing[key] for key in batch])
            if not isinstance(vectors, list) or len(vectors) != len(batch):
                raise ValueError("Unexpected embedding count")
            for key, vector in zip(batch, vectors, strict=True):
                found[key] = self.cache[key] = normalize(vector)
                if len(self.cache) > self.cache_limit:
                    self.cache.popitem(last=False)
            metrics.embeddings.labels("query" if query else "passage").inc(len(batch))
        return [found[key].copy() for key in keys]
