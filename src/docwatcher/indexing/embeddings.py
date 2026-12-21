import asyncio
import math
from collections import OrderedDict
from hashlib import sha256
from typing import Protocol

import httpx

from docwatcher.indexing.enums import EmbeddingVars


class Provider(Protocol):
    @property
    def version(self) -> str: ...

    async def encode(self, texts: list[str]) -> list[list[float]]: ...


class TEI:
    def __init__(self, client: httpx.AsyncClient, model: str, revision: str):
        self.client = client
        self.version = f"{model}@{revision}"

    async def encode(self, texts: list[str]) -> list[list[float]]:
        for attempt in range(3):
            try:
                response = await self.client.post(
                    "/embed", json={"inputs": texts, "truncate": True, "normalize": True}
                )
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                if attempt == 2 or (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code < 500
                    and exc.response.status_code != 429
                ):
                    raise
                await asyncio.sleep(0.5 * 2**attempt)
        raise RuntimeError("Embedding retry limit reached")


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
    def __init__(self, provider: Provider, batch_size: int):
        if batch_size <= 0:
            raise ValueError("Batch size must be positive")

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
                found[key] = self.cache[key]
                self.cache.move_to_end(key)
            else:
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
                if len(self.cache) > EmbeddingVars.CACHE_LIMIT:
                    self.cache.popitem(last=False)
        return [found[key].copy() for key in keys]
