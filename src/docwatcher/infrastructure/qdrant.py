from collections.abc import AsyncIterator
from itertools import batched
from typing import Any
from uuid import UUID

import httpx
from pydantic import TypeAdapter

from docwatcher.dto.search import Filters, Hit, Question
from docwatcher.indexing.enums import EmbeddingVars
from docwatcher.models import DocumentChunk, VectorJob

hits = TypeAdapter(list[Hit])


def match(field: str, value: str | UUID) -> dict[str, Any]:
    return {"key": field, "match": {"value": str(value)}}


class Qdrant:
    def __init__(self, client: httpx.AsyncClient, collection: str):
        self.client = client
        self.collection = collection
        self.path = f"/collections/{collection}"

    def target(self, collection: str) -> "Qdrant":
        return self if collection == self.collection else Qdrant(self.client, collection)

    async def ensure(self) -> None:
        expected = {"size": EmbeddingVars.DIMENSION, "distance": "Cosine"}
        info = await self.client.get(self.path)
        if info.status_code == 404:
            created = await self.client.put(self.path, json={"vectors": expected})
            if created.status_code != 409:
                created.raise_for_status()
            info = await self.client.get(self.path)
        result = info.raise_for_status().json()["result"]
        vectors = result["config"]["params"]["vectors"]
        if not isinstance(vectors, dict) or any(vectors.get(k) != v for k, v in expected.items()):
            raise ValueError("Incompatible Qdrant collection")
        for field in ("tenant_id", "document_id", "version_id", "bucket", "run_id"):
            if field not in result.get("payload_schema", {}):
                response = await self.client.put(
                    f"{self.path}/index?wait=true",
                    json={"field_name": field, "field_schema": "keyword"},
                )
                if response.status_code != 409:
                    self._completed(response)

    async def upsert(
        self, job: VectorJob, chunks: list[DocumentChunk], vectors: list[list[float]], model: str
    ) -> None:
        points = [
            {
                "id": str(chunk.id),
                "vector": vector,
                "payload": {
                    "bucket": job.bucket,
                    "tenant_id": str(job.tenant_id),
                    "document_id": str(job.document_id),
                    "version_id": str(job.version_id),
                    "version": chunk.version,
                    "run_id": str(job.run_id),
                    "model": model,
                    "chunk_index": chunk.chunk_index,
                    "page_number": chunk.page_number,
                    "start_offset": chunk.start_offset,
                    "end_offset": chunk.end_offset,
                    "content_hash": chunk.content_hash,
                    "metadata": chunk.attributes,
                },
            }
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        response = await self.client.put(f"{self.path}/points?wait=true", json={"points": points})
        self._completed(response)

    async def _missing_collection(self, response: httpx.Response) -> bool:
        # A proxy can return 404 for a broken route even if the collection is intact.
        if response.status_code != 404:
            return False
        info = await self.client.get(f"{self.path}/exists")
        return info.raise_for_status().json()["result"]["exists"] is False

    async def delete(self, filters: dict[str, Any]) -> None:
        response = await self.client.post(
            f"{self.path}/points/delete?wait=true", json={"filter": filters}
        )
        if await self._missing_collection(response):
            return
        self._completed(response)

    async def cleanup(self, job: VectorJob, *, only_run: bool = False) -> None:
        conditions = [
            match(field, getattr(job, field))
            for field in ("tenant_id", "document_id", "version_id")
        ]
        filters: dict[str, Any] = {"must": conditions}
        if only_run:
            conditions.append(match("run_id", job.run_id))
        elif not job.cleanup:
            filters["must_not"] = [match("run_id", job.run_id)]
        await self.delete(filters)

    async def count(self, version_id: UUID, run_id: UUID) -> int:
        response = await self.client.post(
            f"{self.path}/points/count",
            json={
                "exact": True,
                "filter": {"must": [match("version_id", version_id), match("run_id", run_id)]},
            },
        )
        if await self._missing_collection(response):
            return 0
        count = response.raise_for_status().json()["result"]["count"]
        if type(count) is not int or count < 0:
            raise ValueError("Invalid Qdrant point count")
        return count

    async def pages(self, bucket: str) -> AsyncIterator[list[dict[str, Any]]]:
        offset = None
        while True:
            response = await self.client.post(
                f"{self.path}/points/scroll",
                json={
                    "filter": {"must": [match("bucket", bucket)]},
                    "limit": 256,
                    "offset": offset,
                    "with_vector": False,
                    "with_payload": ["version_id", "run_id"],
                },
            )
            if await self._missing_collection(response):
                return
            result = response.raise_for_status().json()["result"]
            yield result["points"]
            offset = result.get("next_page_offset")
            if offset is None:
                return

    @staticmethod
    def _completed(response: httpx.Response) -> None:
        if response.raise_for_status().json()["result"]["status"] != "completed":
            raise ValueError("Qdrant write incomplete")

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
    ) -> list[Hit]:
        conditions = [
            match("tenant_id", tenant),
            match("bucket", bucket),
            match("model", model),
        ]
        if filters.document_id:
            conditions.append(match("document_id", filters.document_id))
        elif isinstance(filters, Question) and filters.document_ids:
            conditions.append(
                {"key": "document_id", "match": {"any": list(map(str, filters.document_ids))}}
            )
        if filters.format:
            conditions.append(match("metadata.format", filters.format))
        page_range = {}
        if filters.page_from:
            page_range["gte"] = filters.page_from
        if filters.page_to:
            page_range["lte"] = filters.page_to
        if page_range:
            conditions.append({"key": "page_number", "range": page_range})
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
            response = await self.client.post(
                f"{self.path}/points/query/batch",
                json={"searches": searches},
            )
            batches = response.raise_for_status().json()["result"]
            for group, result in zip(groups, batches, strict=True):
                permitted = set(group)
                candidates.extend(
                    h
                    for h in hits.validate_python(result["points"])
                    if h.score_type == "cosine"
                    and h.score >= threshold
                    and h.payload.run_id in permitted
                )
            candidates.sort(key=lambda hit: hit.score, reverse=True)
            del candidates[limit:]
        return candidates
