from typing import Any

import httpx

from docwatcher.indexing.enums import EmbeddingVars
from docwatcher.models import DocumentChunk, VectorJob


class Qdrant:
    def __init__(self, client: httpx.AsyncClient, collection: str):
        self.client = client
        self.path = f"/collections/{collection}"

    async def ensure(self) -> None:
        expected = {"size": EmbeddingVars.DIMENSION, "distance": "Cosine"}
        info = await self.client.get(self.path)
        if info.status_code == 404:
            created = await self.client.put(self.path, json={"vectors": expected})
            if created.status_code != 409:
                created.raise_for_status()
            info = await self.client.get(self.path)
        vectors = info.raise_for_status().json()["result"]["config"]["params"]["vectors"]
        if any(vectors.get(k) != v for k, v in expected.items()):
            raise ValueError("Incompatible Qdrant collection")

    async def upsert(
        self, job: VectorJob, chunks: list[DocumentChunk], vectors: list[list[float]], model: str
    ) -> None:
        points = [
            {
                "id": str(chunk.id),
                "vector": vector,
                "payload": {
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

    async def cleanup(self, job: VectorJob) -> None:
        filters: dict[str, Any] = {
            "must": [
                {"key": field, "match": {"value": str(getattr(job, field))}}
                for field in ("tenant_id", "document_id", "version_id")
            ]
        }
        if not job.cleanup:
            filters["must_not"] = [{"key": "run_id", "match": {"value": str(job.run_id)}}]
        response = await self.client.post(
            f"{self.path}/points/delete?wait=true", json={"filter": filters}
        )
        if job.cleanup and response.status_code == 404:
            return
        self._completed(response)

    @staticmethod
    def _completed(response: httpx.Response) -> None:
        if response.raise_for_status().json()["result"]["status"] != "completed":
            raise ValueError("Qdrant write incomplete")
