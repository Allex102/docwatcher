from collections.abc import Awaitable, Callable
from itertools import zip_longest
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from docwatcher.dto import Result
from docwatcher.exceptions import ContextChanged, LLMUnavailable
from docwatcher.rag.context import trim_edges
from docwatcher.rag.query import comparison_query
from docwatcher.schemas import Question
from docwatcher.schemas.rag import QueryText

if TYPE_CHECKING:
    from docwatcher.rag.service import RAGService

type Observation = list[dict[str, object]]
Reference = Annotated[int, Field(ge=1, le=100)]


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DocumentArgs(Empty):
    document: Reference


class SearchArgs(Empty):
    query: QueryText
    document: Reference | None = None


class RelatedArgs(Empty):
    chunk: Reference


class DocumentTools:
    """References exist only for this request. The model never supplies database IDs."""

    def __init__(self, service: "RAGService", request: Question, timings: dict[str, float]):
        self.service = service
        self.request = request
        self.timings = timings
        self.documents: list[UUID] = []
        self.chunks: list[Result] = []
        self.batches: list[list[Result]] = []

    def registry(self) -> dict[str, StructuredTool]:
        definitions: list[tuple[Callable[..., Awaitable[Observation]], type[Empty], str]]
        if self.request.compare_versions:
            definitions = [
                (self.compare_versions, Empty, "Сравнить две версии, выбранные пользователем."),
            ]
        else:
            definitions = [
                (
                    self.search_documents,
                    SearchArgs,
                    "Найти фрагменты по запросу query. Необязательный document из результатов.",
                ),
                (self.list_documents, Empty, "Список доступных документов и их номеров document."),
                (self.get_document_metadata, DocumentArgs, "Название, размер и число фрагментов."),
                (self.get_document_versions, DocumentArgs, "Список проиндексированных версий."),
                (self.get_related_chunks, RelatedArgs, "Прочитать соседние фрагменты для chunk."),
            ]
        return {
            fn.__name__: StructuredTool.from_function(
                coroutine=fn, name=fn.__name__, description=description, args_schema=schema
            )
            for fn, schema, description in definitions
        }

    def _reference(self, document: UUID) -> int:
        if document not in self.documents:
            self.documents.append(document)
        return self.documents.index(document) + 1

    def _resolve(self, ref: int) -> UUID:
        if ref > len(self.documents):
            raise LLMUnavailable
        return self.documents[ref - 1]

    async def _catalog(self, document: int | None = None, *, versions: bool = False) -> Observation:
        target = self._resolve(document) if document is not None else None
        async with self.service.transaction() as repo:
            rows = await repo.catalog(self.request, target, versions=versions)
        return [
            {
                "document": self._reference(doc),
                "filename": name[:100],
                "version": version,
                **({"bytes": size, "chunks": count} if document and not versions else {}),
            }
            for doc, name, version, size, count in rows
        ]

    async def list_documents(self) -> Observation:
        return await self._catalog()

    async def get_document_metadata(self, document: int) -> Observation:
        return await self._catalog(document)

    async def get_document_versions(self, document: int) -> Observation:
        return await self._catalog(document, versions=True)

    async def _record(self, batch: list[Result]) -> Observation:
        self.batches.append(batch)
        observations: Observation = []
        preview = batch[:5]
        neighbors = {
            (p.document_id, p.version, p.page_number, p.chunk_index): (p.start_offset, p.content)
            for p in (r.passage for r in preview)
        }
        if any(r.chunk_count > 1 for r in preview):
            async with self.service.transaction() as repo:
                neighbors.update(await repo.context_neighbors(self.request, preview))
        for result in preview:
            p = trim_edges(result.passage, neighbors)
            if p is None:
                continue
            self.chunks.append(result)
            observations.append(
                {
                    "chunk": len(self.chunks),
                    "document": self._reference(p.document_id),
                    "filename": p.filename[:100],
                    "version": p.version,
                    "text": p.content[:200],
                }
            )
        return observations

    async def _search(
        self, query: str, scope: Question, version: int | None = None
    ) -> list[Result]:
        stages: dict[str, float] = {}
        batch = await self.service.retrieve(query, scope, stages, version=version)
        for key, elapsed in stages.items():
            self.timings[key] = round(self.timings.get(key, 0) + elapsed, 3)
        return batch

    async def search_documents(self, query: str, document: int | None = None) -> Observation:
        scope = self.request
        if document is not None:
            target = self._resolve(document)
            if scope.document_id is not None and scope.document_id != target:
                raise LLMUnavailable
            scope = scope.model_copy(update={"document_id": target})
        return await self._record(await self._search(query, scope))

    async def get_related_chunks(self, chunk: int) -> Observation:
        if chunk > len(self.chunks):
            raise LLMUnavailable
        async with self.service.transaction() as repo:
            related = await repo.related(self.request, self.chunks[chunk - 1])
        return await self._record(related)

    async def compare_versions(self) -> Observation:
        assert self.request.compare_versions
        query = comparison_query(self.request.question)
        for number in self.request.compare_versions:
            batch = await self._search(query, self.request, number)
            batch = [r for r in batch if r.passage.version == number]
            if not batch:
                self.batches.clear()
                return []
            self.batches.append(batch)
        return []

    async def evidence(self) -> list[Result]:
        # Interleave searches so that one subquestion cannot fill the whole context.
        unique: dict[UUID, Result] = {}
        for row in zip_longest(*self.batches):
            for result in row:
                if result is not None:
                    unique.setdefault(result.hit.id, result)
        selected = list(unique.values())[: self.request.top_k]
        async with self.service.transaction() as repo:
            current = await repo.hydrate(self.request, [r.hit for r in selected])
        if current != selected:
            raise ContextChanged
        return current
