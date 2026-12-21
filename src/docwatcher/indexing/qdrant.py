from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx

from docwatcher.indexing.enums import EmbeddingVars
from docwatcher.models import DocumentChunk, VectorJob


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

    async def delete(self, filters: dict[str, Any]) -> None:
        response = await self.client.post(
            f"{self.path}/points/delete?wait=true", json={"filter": filters}
        )
        if response.status_code == 404:
            # An absent collection is already empty. A broken route is not confirmation.
            info = await self.client.get(f"{self.path}/exists")
            if info.raise_for_status().json()["result"]["exists"] is False:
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
        if response.status_code == 404:
            return 0
        return int(response.raise_for_status().json()["result"]["count"])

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
            if response.status_code == 404:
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
