from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, func, select, text, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from docwatcher.config import Settings
from docwatcher.documents.enums import VersionStatus
from docwatcher.dto.rag import Neighbors, Result
from docwatcher.exceptions import ContextChanged, SearchUnavailable
from docwatcher.models import ChatTurn, Document, DocumentChunk, DocumentVersion, VectorJob
from docwatcher.models.ingestion import CHUNK_TSVECTOR
from docwatcher.schemas import Answer, Filters, HistoryItem, Hit, Passage, Payload, Question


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

    def _eligible(
        self, filters: Filters, *, catalog: bool = False
    ) -> Select[tuple[UUID, UUID, str]]:
        settings = self.settings
        if not settings.s3:
            raise SearchUnavailable
        newer = aliased(DocumentVersion)
        scope = (
            ~select(newer.id)
            .where(newer.document_id == Document.id, newer.version > DocumentVersion.version)
            .exists()
        )
        if isinstance(filters, Question) and filters.compare_versions and filters.document_id:
            scope = DocumentVersion.version.in_(filters.compare_versions)
        return (
            select(VectorJob.run_id, DocumentVersion.id, DocumentVersion.filename)
            .select_from(Document)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .join(VectorJob, VectorJob.version_id == DocumentVersion.id)
            .where(
                Document.tenant_id == self.tenant,
                Document.owner_id == self.owner,
                Document.deleting.is_(False),
                Document.id == filters.document_id if filters.document_id else true(),
                DocumentVersion.tenant_id == self.tenant,
                DocumentVersion.status == VersionStatus.INDEXED,
                DocumentVersion.filename == filters.filename if filters.filename else true(),
                true() if catalog else scope,
                VectorJob.tenant_id == self.tenant,
                VectorJob.document_id == Document.id,
                VectorJob.bucket == settings.s3.bucket,
                VectorJob.collection == settings.qdrant_collection,
                VectorJob.model == settings.model_version,
                VectorJob.available_at.is_(None),
                VectorJob.cleanup.is_(False),
            )
        )

    async def eligible_runs(self, filters: Filters, version: int | None = None) -> list[UUID]:
        stmt = self._eligible(filters).with_only_columns(VectorJob.run_id)
        if version is not None:
            stmt = stmt.where(DocumentVersion.version == version)
        return list(await self.session.scalars(stmt))

    def _chunks(
        self, filters: Filters, *, catalog: bool = False
    ) -> Select[tuple[UUID, UUID, str, DocumentChunk]]:
        stmt = (
            self._eligible(filters, catalog=catalog)
            .add_columns(DocumentChunk)
            .join(
                DocumentChunk,
                and_(
                    DocumentChunk.tenant_id == self.tenant,
                    DocumentChunk.document_id == Document.id,
                    DocumentChunk.version == DocumentVersion.version,
                ),
            )
        )
        if filters.format:
            stmt = stmt.where(DocumentChunk.attributes["format"].as_string() == filters.format)
        if filters.page_from:
            stmt = stmt.where(DocumentChunk.page_number >= filters.page_from)
        if filters.page_to:
            stmt = stmt.where(DocumentChunk.page_number <= filters.page_to)
        return stmt

    async def catalog(
        self, filters: Filters, document: UUID | None = None, *, versions: bool = False
    ) -> list[tuple[UUID, str, int, int, int]]:
        """Only metadata from authorized, indexed versions with matching chunks."""
        stmt = (
            self._chunks(filters, catalog=versions and document is not None)
            .with_only_columns(
                Document.id,
                DocumentVersion.filename,
                DocumentVersion.version,
                DocumentVersion.size_bytes,
                DocumentVersion.chunk_count,
            )
            .where(Document.id == document if document is not None else true())
            .distinct()
            .order_by(DocumentVersion.version.desc(), DocumentVersion.filename, Document.id)
            .limit(10)
        )
        return list((await self.session.execute(stmt)).tuples())

    async def related(self, filters: Filters, anchor: Result) -> list[Result]:
        p = anchor.passage
        stmt = (
            self._chunks(filters)
            .with_only_columns(DocumentChunk.id, DocumentChunk.content_hash)
            .where(
                VectorJob.run_id == anchor.hit.payload.run_id,
                DocumentChunk.document_id == p.document_id,
                DocumentChunk.page_number == p.page_number,
                DocumentChunk.chunk_index.in_([p.chunk_index - 1, p.chunk_index + 1]),
            )
            .order_by(DocumentChunk.chunk_index)
        )
        hits = [
            Hit(
                id=chunk,
                score=0,
                score_type="adjacent",
                payload=anchor.hit.payload.model_copy(update={"content_hash": digest}),
            )
            for chunk, digest in await self.session.execute(stmt)
        ]
        return await self.hydrate(filters, hits)

    async def keyword_search(
        self, queries: list[str], filters: Filters, limit: int, version: int | None = None
    ) -> list[Hit]:
        # plainto_tsquery treats the bound user text as data, never as tsquery syntax.
        config = text("'russian'::regconfig")
        terms: ColumnElement[str] = func.plainto_tsquery(config, queries[0])
        for query in queries[1:]:
            terms = terms.op("||")(func.plainto_tsquery(config, query))
        rank = func.ts_rank_cd(CHUNK_TSVECTOR, terms)
        stmt = (
            self._chunks(filters)
            .with_only_columns(
                VectorJob.run_id,
                DocumentVersion.id,
                DocumentChunk.id,
                DocumentChunk.content_hash,
                rank,
            )
            .where(CHUNK_TSVECTOR.bool_op("@@")(terms))
            .where(DocumentVersion.version == version if version is not None else true())
            .order_by(rank.desc(), DocumentChunk.id)
            .limit(limit)
        )
        return [
            Hit(
                id=chunk,
                score=score,
                score_type="keyword",
                payload=Payload(run_id=run, version_id=version, content_hash=digest),
            )
            for run, version, chunk, digest, score in await self.session.execute(stmt)
        ]

    async def hydrate(self, filters: Filters, candidates: list[Hit]) -> list[Result]:
        if not candidates:
            return []
        stmt = (
            self._chunks(filters)
            .add_columns(DocumentVersion.chunk_count)
            .where(DocumentChunk.id.in_([h.id for h in candidates]))
        )
        rows = await self.session.execute(stmt)
        by_id = {
            chunk.id: (run, version, name, chunk, count)
            for run, version, name, chunk, count in rows
        }
        results = []
        for hit in candidates:
            if hit.id not in by_id:
                continue
            run, version, name, chunk, count = by_id[hit.id]
            if (
                hit.payload.run_id != run
                or hit.payload.version_id != version
                or hit.payload.content_hash != chunk.content_hash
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
                        score_type=hit.score_type,
                        download_url=url,
                    ),
                    chunk_count=count,
                )
            )
        return results

    async def context_neighbors(self, request: Question, results: list[Result]) -> Neighbors:
        """One scoped lookup for missing neighbors, including older fixed-size chunks."""
        selected = {(r.hit.payload.run_id, r.passage.chunk_index) for r in results}
        missing = {
            (r.hit.payload.run_id, index)
            for r in results
            for index in (r.passage.chunk_index - 1, r.passage.chunk_index + 1)
            if 0 <= index < r.chunk_count
        } - selected
        if not missing:
            return {}
        stmt = (
            self._chunks(request)
            .with_only_columns(DocumentChunk)
            .where(tuple_(VectorJob.run_id, DocumentChunk.chunk_index).in_(missing))
        )
        return {
            (c.document_id, c.version, c.page_number, c.chunk_index): (c.start_offset, c.content)
            for c in await self.session.scalars(stmt)
        }

    async def save_turn(self, request: Question, results: list[Result], answer: Answer) -> None:
        document_ids = {r.passage.document_id for r in results}
        if document_ids:
            # At READ COMMITTED a statement that waits on a document lock still
            # sees its original snapshot of the joined versions. Lock first,
            # then read the current versions and generations in a new statement.
            locked = await self.session.scalars(
                select(Document.id)
                .where(
                    Document.tenant_id == self.tenant,
                    Document.owner_id == self.owner,
                    Document.deleting.is_(False),
                    Document.id.in_(document_ids),
                )
                .order_by(Document.id)
                .with_for_update(read=True)
            )
            if set(locked) != document_ids:
                raise ContextChanged
            # Background reconciliation locks versions directly when it requeues them.
            await self.session.execute(
                select(DocumentVersion.id)
                .where(
                    DocumentVersion.id.in_([r.hit.payload.version_id for r in results]),
                    DocumentVersion.tenant_id == self.tenant,
                )
                .order_by(DocumentVersion.id)
                .with_for_update(read=True)
            )
            current = await self.hydrate(request, [r.hit for r in results])
            if results != current:
                raise ContextChanged
        self.session.add(
            ChatTurn(
                tenant_id=self.tenant,
                owner_id=self.owner,
                question=request.question,
                documents=sorted(map(str, document_ids)),
                response=answer.model_dump(mode="json"),
            )
        )

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        turns = await self.session.scalars(
            select(ChatTurn)
            .where(ChatTurn.tenant_id == self.tenant, ChatTurn.owner_id == self.owner)
            .order_by(ChatTurn.created_at.desc(), ChatTurn.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [HistoryItem.model_validate(turn) for turn in turns]
