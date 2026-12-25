from uuid import UUID

from sqlalchemy import Select, and_, select, true
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from docwatcher.documents.enums import VersionStatus
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.service import DocumentService
from docwatcher.dto.rag import Result
from docwatcher.exceptions import ContextChanged, SearchUnavailable
from docwatcher.models import ChatTurn, Document, DocumentChunk, DocumentVersion, VectorJob
from docwatcher.schemas import Answer, Filters, HistoryItem, Hit, Passage, Question
from docwatcher.config import Settings


class RAGRepository:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        tenant: UUID,
        owner: UUID,
    ):
        self.session = session
        self.settings = settings
        self.tenant = tenant
        self.owner = owner

    def eligible(self, docs: DocumentService, filters: Filters) -> Select[tuple[UUID, UUID, str]]:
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
        self,
        repo: DocumentRepository,
        docs: DocumentService,
        filters: Filters,
        candidates: list[Hit],
    ) -> list[Result]:
        if not candidates:
            return []
        stmt = (
            self.eligible(docs, filters)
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

    async def save_turn(
        self, docs: DocumentService, request: Question, results: list[Result], answer: Answer
    ) -> None:
        document_ids = {r.passage.document_id for r in results}
        async with docs.transaction() as repo:
            if document_ids:
                # At READ COMMITTED a statement that waits on a document lock still
                # sees its original snapshot of the joined versions. Lock first,
                # then read the current versions and generations in a new statement.
                locked = await repo.session.scalars(
                    select(Document.id)
                    .where(
                        Document.tenant_id == docs.tenant,
                        Document.owner_id == docs.owner,
                        Document.deleting.is_(False),
                        Document.id.in_(document_ids),
                    )
                    .order_by(Document.id)
                    .with_for_update(read=True)
                )
                if set(locked) != document_ids:
                    raise ContextChanged
                # Background reconciliation locks versions directly when it requeues them.
                await repo.session.execute(
                    select(DocumentVersion.id)
                    .where(
                        DocumentVersion.id.in_([r.hit.payload.version_id for r in results]),
                        DocumentVersion.tenant_id == docs.tenant,
                    )
                    .order_by(DocumentVersion.id)
                    .with_for_update(read=True)
                )
                current = await self.hydrate(repo, docs, request, [r.hit for r in results])
                if results != current:
                    raise ContextChanged
            repo.session.add(
                ChatTurn(
                    tenant_id=docs.tenant,
                    owner_id=docs.owner,
                    question=request.question,
                    documents=sorted(map(str, document_ids)),
                    response=answer.model_dump(mode="json"),
                )
            )

    async def history(self, docs: DocumentService, limit: int, offset: int) -> list[HistoryItem]:
        async with docs.transaction() as repo:
            turns = await repo.session.scalars(
                select(ChatTurn)
                .where(ChatTurn.tenant_id == docs.tenant, ChatTurn.owner_id == docs.owner)
                .order_by(ChatTurn.created_at.desc(), ChatTurn.id.desc())
                .limit(limit)
                .offset(offset)
            )
            return [HistoryItem.model_validate(turn) for turn in turns]
