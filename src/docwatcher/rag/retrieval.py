"""Search Qdrant within the authorized generations."""

from typing import Protocol
from uuid import UUID

import httpx

from docwatcher.config import Settings
from docwatcher.dto.search import Filters, Hit
from docwatcher.exceptions import SearchUnavailable
from docwatcher.indexing.embeddings import Embeddings, VerifiedProvider

from .timing import measure


class VectorStore(Protocol):
    async def search(
        self,
        runs: list[UUID],
        vector: list[float],
        filters: Filters,
        *,
        tenant: UUID,
        bucket: str,
        model: str,
        threshold: float,
        limit: int,
    ) -> list[Hit]: ...


class Retriever:
    def __init__(self, provider: VerifiedProvider, store: VectorStore, cache_limit: int):
        self.provider = provider
        self.embed = Embeddings(provider, 1, cache_limit)
        self.store = store

    async def search(
        self,
        query: str,
        filters: Filters,
        runs: list[UUID],
        *,
        tenant: UUID,
        settings: Settings,
        timings: dict[str, float] | None = None,
    ) -> list[Hit]:
        if not settings.s3 or self.provider.version != settings.model_version:
            raise SearchUnavailable
        threshold = settings.rag_min_score if filters.min_score is None else filters.min_score
        try:
            with measure(timings, "embedding_ms"):
                await self.provider.verify()
                (vector,) = await self.embed.encode([query], query=True)
            with measure(timings, "vector_search_ms"):
                return await self.store.search(
                    runs,
                    vector,
                    filters,
                    tenant=tenant,
                    bucket=settings.s3.bucket,
                    model=settings.model_version,
                    threshold=threshold,
                    limit=filters.top_k * 3,
                )
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise SearchUnavailable from exc
