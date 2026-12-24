"""Restrict vector search to authorized generations and hydrate text from PostgreSQL."""

from dataclasses import dataclass
from itertools import batched
from uuid import UUID

import httpx
from pydantic import BaseModel, FiniteFloat, TypeAdapter
from sqlalchemy import Select, and_, select, true
from sqlalchemy.orm import aliased

from docwatcher.documents.enums import VersionStatus
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.service import DocumentService
from docwatcher.exceptions import AppError
from docwatcher.indexing.embeddings import TEI, Embeddings
from docwatcher.indexing.qdrant import Qdrant, match
from docwatcher.models import Document, DocumentChunk, DocumentVersion, VectorJob

from .schemas import Filters, Passage


class SearchUnavailable(AppError):
    status_code = 503
    code = "search_unavailable"
    detail = "Document search unavailable"


class Payload(BaseModel):
    run_id: UUID
    version_id: UUID
    content_hash: str


class Hit(BaseModel):
    id: UUID
    score: FiniteFloat
    payload: Payload


hits = TypeAdapter(list[Hit])


@dataclass
class Result:
    hit: Hit
    passage: Passage


def eligible(docs: DocumentService, filters: Filters) -> Select[tuple[UUID, UUID, str]]:
    settings = docs.settings
    if not settings.s3:
        raise SearchUnavailable
    newer = aliased(DocumentVersion)
    return (
        select(VectorJob.run_id, DocumentVersion.id, DocumentVersion.filename)
        .select_from(Document)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .join(VectorJob, VectorJob.version_id == DocumentVersion.id)
        .where(
            Document.tenant_id == docs.tenant,
            Document.owner_id == docs.owner,
            Document.deleting.is_(False),
            Document.id == filters.document_id if filters.document_id else true(),
            DocumentVersion.tenant_id == docs.tenant,
            DocumentVersion.status == VersionStatus.INDEXED,
            ~select(newer.id)
            .where(newer.document_id == Document.id, newer.version > DocumentVersion.version)
            .exists(),
            VectorJob.tenant_id == docs.tenant,
            VectorJob.document_id == Document.id,
            VectorJob.bucket == settings.s3.bucket,
            VectorJob.collection == settings.qdrant_collection,
            VectorJob.model == settings.model_version,
            VectorJob.available_at.is_(None),
            VectorJob.cleanup.is_(False),
        )
    )


async def hydrate(
    repo: DocumentRepository,
    docs: DocumentService,
    filters: Filters,
    candidates: list[Hit],
    *,
    lock: bool = False,
) -> list[Result]:
    if not candidates:
        return []
    stmt = (
        eligible(docs, filters)
        .add_columns(DocumentChunk)
        .join(
            DocumentChunk,
            and_(
                DocumentChunk.tenant_id == docs.tenant,
                DocumentChunk.document_id == Document.id,
                DocumentChunk.version == DocumentVersion.version,
            ),
        )
        .where(DocumentChunk.id.in_([h.id for h in candidates]))
    )
    if lock:
        # Serialize history insertion with the document tombstone. No model I/O under lock.
        stmt = stmt.order_by(Document.id).with_for_update(read=True, of=Document)
    rows = await repo.session.execute(stmt)
    by_id = {chunk.id: (run, version, name, chunk) for run, version, name, chunk in rows}
    results = []
    for hit in candidates:
        if hit.id not in by_id:
            continue
        run, version, name, chunk = by_id[hit.id]
        if (
            hit.payload.run_id != run
            or hit.payload.version_id != version
            or hit.payload.content_hash != chunk.content_hash
            or (filters.format and chunk.attributes.get("format") != filters.format)
        ):
            continue
        del by_id[hit.id]
        url = f"/api/v1/documents/{chunk.document_id}/versions/{chunk.version}/download"
        results.append(
            Result(
                hit,
                Passage(
                    document_id=chunk.document_id,
                    version=chunk.version,
                    filename=name,
                    chunk_id=chunk.id,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    start_offset=chunk.start_offset,
                    end_offset=chunk.end_offset,
                    content=chunk.content,
                    score=hit.score,
                    download_url=url,
                ),
            )
        )
        if len(results) == filters.top_k:
            break
    return results


class Retriever:
    def __init__(self, provider: TEI, store: Qdrant, cache_limit: int):
        self.provider = provider
        self.embed = Embeddings(provider, 1, cache_limit)
        self.store = store

    async def search(self, docs: DocumentService, query: str, filters: Filters) -> list[Result]:
        async with docs.transaction() as repo:
            runs = list(await repo.session.scalars(eligible(docs, filters)))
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
            candidates: list[Hit] = []
            limit = filters.top_k * 3
            for batch in batched(runs, 256):
                allowed = {"key": "run_id", "match": {"any": [str(run) for run in batch]}}
                response = await self.store.client.post(
                    f"{self.store.path}/points/query",
                    json={
                        "query": vector,
                        "filter": {"must": [*conditions, allowed]},
                        "score_threshold": threshold,
                        "limit": limit,
                        "with_payload": ["run_id", "version_id", "content_hash"],
                        "with_vector": False,
                    },
                )
                points = response.raise_for_status().json()["result"]["points"]
                candidates.extend(
                    h
                    for h in hits.validate_python(points)
                    if h.score >= threshold and h.payload.run_id in batch
                )
                candidates.sort(key=lambda hit: hit.score, reverse=True)
                del candidates[limit:]
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise SearchUnavailable from exc
        async with docs.transaction() as repo:
            return await hydrate(repo, docs, filters, candidates)
