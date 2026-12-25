"""Restrict vector search to authorized generations and hydrate text from PostgreSQL."""

from itertools import batched
from typing import Any
from uuid import UUID

import httpx
from pydantic import TypeAdapter

from docwatcher.documents.service import DocumentService
from docwatcher.dto.rag import Result
from docwatcher.exceptions import SearchUnavailable
from docwatcher.indexing.embeddings import TEI, Embeddings
from docwatcher.indexing.qdrant import Qdrant, match
from docwatcher.models import VectorJob
from docwatcher.schemas import Filters, Hit

from .repository import RAGRepository

hits = TypeAdapter(list[Hit])


class Retriever:
    def __init__(self, provider: TEI, store: Qdrant, cache_limit: int):
        self.provider = provider
        self.embed = Embeddings(provider, 1, cache_limit)
        self.store = store

    async def search(self, docs: DocumentService, query: str, filters: Filters) -> list[Result]:
        async with docs.transaction() as repo:
            rag = RAGRepository(
                repo.session,
                docs.settings,
                docs.tenant,
                docs.owner,
            )
            runs = list(
                await repo.session.scalars(
                    rag.eligible(docs, filters).with_only_columns(VectorJob.run_id)
                )
            )
        if not runs:
            return []
        settings = docs.settings
        if not settings.s3 or self.provider.version != settings.model_version:
            raise SearchUnavailable
        threshold = settings.rag_min_score if filters.min_score is None else filters.min_score
        conditions = [
            match("tenant_id", docs.tenant),
            match("bucket", settings.s3.bucket),
            match("model", settings.model_version),
        ]
        if filters.document_id:
            conditions.append(match("document_id", filters.document_id))
        if filters.format:
            conditions.append(match("metadata.format", filters.format))
        try:
            await self.provider.verify()
            (vector,) = await self.embed.encode([query], query=True)
            candidates = await self._candidates(
                runs, vector, conditions, threshold, filters.top_k * 3
            )
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise SearchUnavailable from exc
        async with docs.transaction() as repo:
            rag = RAGRepository(
                repo.session,
                docs.settings,
                docs.tenant,
                docs.owner,
            )
            return await rag.hydrate(repo, docs, filters, candidates)

    async def _candidates(
        self,
        runs: list[UUID],
        vector: list[float],
        conditions: list[dict[str, Any]],
        threshold: float,
        limit: int,
    ) -> list[Hit]:
        # Bound both the filter per search and the number of searches per round trip.
        candidates: list[Hit] = []
        for groups in batched(batched(runs, 256), 8):
            searches = []
            for group in groups:
                allowed = {"key": "run_id", "match": {"any": [str(run) for run in group]}}
                searches.append(
                    {
                        "query": vector,
                        "filter": {"must": [*conditions, allowed]},
                        "score_threshold": threshold,
                        "limit": limit,
                        "with_payload": ["run_id", "version_id", "content_hash"],
                        "with_vector": False,
                    }
                )
            response = await self.store.client.post(
                f"{self.store.path}/points/query/batch",
                json={"searches": searches},
            )
            batches = response.raise_for_status().json()["result"]
            for group, result in zip(groups, batches, strict=True):
                permitted = set(group)
                candidates.extend(
                    h
                    for h in hits.validate_python(result["points"])
                    if h.score >= threshold and h.payload.run_id in permitted
                )
            candidates.sort(key=lambda hit: hit.score, reverse=True)
            del candidates[limit:]
        return candidates
