from collections.abc import Awaitable, Callable
from itertools import zip_longest
from typing import TYPE_CHECKING
from uuid import UUID

from langchain_core.tools import StructuredTool

from docwatcher.dto import Result
from docwatcher.dto.search import Passage, Question
from docwatcher.exceptions import ContextChanged, LLMUnavailable
from docwatcher.rag.context import trim_edges
from docwatcher.rag.query import comparison_query, preprocess

from .schemas import DocumentArgs, Empty, RelatedArgs, SearchArgs

if TYPE_CHECKING:
    from docwatcher.rag.service import RetrievalService

type Observation = list[dict[str, object]]


class DocumentTools:
    """References exist only for this request. The model never supplies database IDs."""

    def __init__(self, service: "RetrievalService", request: Question, timings: dict[str, float]):
        self.service = service
        self.request = request
        self.timings = timings
        self.documents: list[UUID] = []
        self.chunks: list[Result] = []
        self.batches: list[list[Result]] = []
        self.original_searched = False

    @property
    def needs_fallback(self) -> bool:
        return not self.batches and not self.original_searched and not self.request.compare_versions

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
        rows = await self.service.catalog(self.request, target, versions=versions)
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

    async def _usable(self, batch: list[Result]) -> list[tuple[Result, Passage]]:
        # Only usable text can occupy top_k or suppress the fallback. Preserve
        # original chunks for rehydration and exact boundary checks in generation.
        usable: list[tuple[Result, Passage]] = []
        neighbors = {
            (p.document_id, p.version, p.page_number, p.chunk_index): (p.start_offset, p.content)
            for p in (r.passage for r in batch)
        }
        if any(r.chunk_count > 1 for r in batch):
            neighbors.update(await self.service.context_neighbors(self.request, batch))
        for result in batch:
            p = trim_edges(result.passage, neighbors)
            if p is None or not p.content.strip():
                continue
            usable.append((result, p))
        return usable

    async def _record(self, batch: list[Result]) -> Observation:
        usable = await self._usable(batch)
        if not usable:
            return []
        self.batches.append([result for result, _ in usable])
        observations: Observation = []
        for result, p in usable[:5]:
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
        if scope.document_id == self.request.document_id and preprocess(query) == preprocess(
            self.request.question
        ):
            self.original_searched = True
        return await self._record(await self._search(query, scope))

    async def get_related_chunks(self, chunk: int) -> Observation:
        if chunk > len(self.chunks):
            raise LLMUnavailable
        related = await self.service.related(self.request, self.chunks[chunk - 1])
        return await self._record(related)

    async def compare_versions(self) -> Observation:
        assert self.request.compare_versions
        query = comparison_query(self.request.question)
        for number in self.request.compare_versions:
            batch = await self._search(query, self.request, number)
            usable = await self._usable([r for r in batch if r.passage.version == number])
            if not usable:
                self.batches.clear()
                return []
            # Interleaving now reserves one usable result from each version even at top_k=2.
            self.batches.append([result for result, _ in usable])
        return []

    def contributing_calls(self, results: list[Result]) -> int:
        """Credit each selected chunk to the first tool that retrieved it."""
        if self.request.compare_versions:
            return int(bool(results))  # two searches, one tool
        remaining = {r.hit.id for r in results}
        count = 0
        for batch in self.batches:
            before = len(remaining)
            remaining.difference_update(r.hit.id for r in batch)
            if len(remaining) < before:
                count += 1
        return count

    async def evidence(self) -> list[Result]:
        # Interleave searches so that one subquestion cannot fill the whole context.
        unique: dict[UUID, Result] = {}
        for row in zip_longest(*self.batches):
            for result in row:
                if result is not None:
                    unique.setdefault(result.hit.id, result)
        selected = list(unique.values())[: self.request.top_k]
        current = await self.service.hydrate(self.request, [r.hit for r in selected])
        if current != selected:
            raise ContextChanged
        return current
