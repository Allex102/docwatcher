import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from docwatcher.documents.service import DocumentService
from docwatcher.dto import Result
from docwatcher.exceptions import SearchUnavailable
from docwatcher.schemas import Answer, Filters, HistoryItem, Hit, Passage, Question, Search

from .fusion import reciprocal_rank_fusion
from .generation import Generator
from .query import keyword_queries, preprocess
from .repository import RAGRepository
from .reranking import MAX_CANDIDATES, Reranker
from .retrieval import Retriever

logger = logging.getLogger("docwatcher.requests.rag")


class RAGService:
    def __init__(
        self,
        docs: DocumentService,
        retriever: Retriever,
        generator: Generator,
        reranker: Reranker | None = None,
    ):
        self.docs = docs
        self.retriever = retriever
        self.generator = generator
        self.reranker = reranker

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[RAGRepository]:
        async with self.docs.transaction() as repo:
            yield RAGRepository(
                repo.session,
                self.docs.settings,
                self.docs.tenant,
                self.docs.owner,
            )

    async def _retrieve(self, query: str, filters: Filters) -> list[Result]:
        query = preprocess(query)
        limit = filters.top_k * 3
        candidates: list[Hit] = []
        if filters.mode != "keyword":
            async with self.transaction() as repo:
                runs = await repo.eligible_runs(filters)
            if not runs:
                return []
            candidates = await self.retriever.search(
                query, filters, runs, tenant=self.docs.tenant, settings=self.docs.settings
            )

        async with self.transaction() as repo:
            if filters.mode != "semantic":
                lexical = await repo.keyword_search(keyword_queries(query), filters, limit)
                candidates = (
                    reciprocal_rank_fusion(candidates, lexical)
                    if filters.mode == "hybrid"
                    else lexical
                )
            results = await repo.hydrate(filters, candidates)

        if not filters.rerank or not results:
            return results[: filters.top_k]
        if self.reranker is None:
            raise SearchUnavailable
        # Cross-encoder sees only authorized text. Release the connection during inference
        # and recheck permissions and generations before returning any text.
        ranked = await self.reranker.rank(query, results[: min(limit, MAX_CANDIDATES)])
        async with self.transaction() as repo:
            current = await repo.hydrate(filters, ranked)
        return current[: filters.top_k]

    async def search(self, request: Search) -> list[Passage]:
        results = await self._retrieve(request.query, request)
        return [r.passage for r in results]

    async def answer(self, request: Question) -> Answer:
        started = perf_counter()
        results = await self._retrieve(request.question, request)
        retrieved = perf_counter()
        generated = await self.generator.generate(
            request.question, [r.passage for r in results], extractive=request.extractive
        )
        finished = perf_counter()
        # Compare the original chunks, even when only a slice fit the prompt.
        included = {p.chunk_id for p in generated.context}
        async with self.transaction() as repo:
            await repo.save_turn(
                request,
                [r for r in results if r.passage.chunk_id in included],
                generated.answer,
            )
        usage = generated.generation
        logger.info(
            json.dumps(
                {
                    "event": "rag_completed",
                    "mode": request.mode,
                    "rerank": request.rerank,
                    "extractive": request.extractive,
                    "retrieval_ms": round((retrieved - started) * 1000),
                    "generation_ms": round((finished - retrieved) * 1000),
                    "total_ms": round((perf_counter() - started) * 1000),
                    "retrieved_chunks": len(results),
                    "context_chunks": len(generated.context),
                    "prompt_tokens": usage.prompt_tokens if usage else None,
                    "completion_tokens": usage.completion_tokens if usage else None,
                    "tokens_per_second": usage.tokens_per_second if usage else None,
                    "citations": len(generated.answer.sources),
                    "insufficient_context": generated.answer.insufficient_context,
                    "reason": generated.answer.reason,
                    "has_conflict": generated.answer.has_conflict,
                }
            )
        )
        return generated.answer

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        async with self.transaction() as repo:
            return await repo.history(limit, offset)
