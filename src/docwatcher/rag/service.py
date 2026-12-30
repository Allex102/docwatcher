import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from docwatcher.documents.service import DocumentAccess
from docwatcher.dto import Result
from docwatcher.dto.rag import Neighbors
from docwatcher.dto.search import Filters, Hit, Question
from docwatcher.exceptions import SearchUnavailable

from .fusion import reciprocal_rank_fusion
from .query import keyword_queries, preprocess
from .repository import RAGRepository
from .reranking import MAX_CANDIDATES, Reranker
from .retrieval import Retriever
from .timing import measure


class RetrievalService:
    def __init__(
        self,
        docs: DocumentAccess,
        retriever: Retriever,
        reranker: Reranker | None = None,
        *,
        charge: Callable[[str], None] | None = None,
    ):
        self.docs = docs
        self.retriever = retriever
        self.reranker = reranker
        self.charge = charge

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[RAGRepository]:
        async with self.docs.transaction() as scope:
            yield scope.tx.rag(scope.actor, self.docs.settings)

    async def retrieve(
        self, query: str, filters: Filters, timings: dict[str, float], *, version: int | None = None
    ) -> list[Result]:
        with measure(timings, "query_rewriting_ms"):
            query = preprocess(query)
            terms = keyword_queries(query) if filters.mode != "semantic" else []
        limit = filters.top_k * 3
        # Chat needs spare candidates when a passage is discarded during context
        # checks. Public search returns the first top_k ranked hits as before.
        result_limit = limit if isinstance(filters, Question) else filters.top_k

        async def lexical() -> list[Hit]:
            with measure(timings, "keyword_search_ms"):
                async with self.transaction() as repo:
                    return await repo.keyword_search(terms, filters, limit, version)

        if filters.mode == "keyword":
            candidates = await lexical()
        else:
            async with self.transaction() as repo:
                runs = await repo.eligible_runs(filters, version)
            if not runs:
                return []
            # No open SQL transaction during embedding or Qdrant requests.
            vector = self.retriever.search(
                query,
                filters,
                runs,
                tenant=self.docs.tenant,
                settings=self.docs.settings,
                timings=timings,
            )
            if filters.mode == "semantic":
                candidates = await vector
            else:
                try:
                    async with asyncio.TaskGroup() as group:
                        semantic = group.create_task(vector)
                        keyword = group.create_task(lexical())
                except ExceptionGroup as errors:
                    # Preserve the API's normal 403/503 handlers after sibling cancellation.
                    if len(errors.exceptions) == 1:
                        raise errors.exceptions[0] from errors
                    raise
                with measure(timings, "fusion_ms"):
                    candidates = reciprocal_rank_fusion(semantic.result(), keyword.result())

        results = await self.hydrate(filters, candidates)

        if not filters.rerank or not results:
            return results[:result_limit]
        if self.reranker is None:
            raise SearchUnavailable
        # Cross-encoder sees only authorized text. Release the connection during inference
        # and recheck permissions and generations before returning any text.
        with measure(timings, "reranking_ms"):
            ranked = await self.reranker.rank(query, results[: min(limit, MAX_CANDIDATES)])
        current = await self.hydrate(filters, ranked)
        return current[:result_limit]

    async def check_access(self, policy: Literal["search", "chat"]) -> None:
        # Charge a verified account once per request, never for individual tool calls.
        async with self.transaction():
            pass
        if self.charge is not None:
            self.charge(policy)

    async def catalog(
        self, request: Question, document: UUID | None, *, versions: bool
    ) -> list[tuple[UUID, str, int, int, int]]:
        async with self.transaction() as repo:
            return await repo.catalog(request, document, versions=versions)

    async def context_neighbors(self, request: Question, results: list[Result]) -> Neighbors:
        async with self.transaction() as repo:
            return await repo.context_neighbors(request, results)

    async def related(self, request: Question, anchor: Result) -> list[Result]:
        async with self.transaction() as repo:
            return await repo.related(request, anchor)

    async def hydrate(self, filters: Filters, hits: list[Hit]) -> list[Result]:
        async with self.transaction() as repo:
            return await repo.hydrate(filters, hits)
