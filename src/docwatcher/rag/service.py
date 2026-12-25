import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from docwatcher.documents.service import DocumentService
from docwatcher.dto import Result
from docwatcher.schemas import Answer, Filters, HistoryItem, Passage, Question, Search

from .generation import Generator
from .repository import RAGRepository
from .retrieval import Retriever

logger = logging.getLogger("docwatcher.requests.rag")


class RAGService:
    def __init__(self, docs: DocumentService, retriever: Retriever, generator: Generator):
        self.docs = docs
        self.retriever = retriever
        self.generator = generator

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
        async with self.transaction() as repo:
            runs = await repo.eligible_runs(filters)
        if not runs:
            return []
        # Release the database connection during TEI and Qdrant requests.
        candidates = await self.retriever.search(
            query, filters, runs, tenant=self.docs.tenant, settings=self.docs.settings
        )
        async with self.transaction() as repo:
            return await repo.hydrate(filters, candidates)

    async def search(self, request: Search) -> list[Passage]:
        results = await self._retrieve(request.query, request)
        return [r.passage for r in results]

    async def answer(self, request: Question) -> Answer:
        started = perf_counter()
        results = await self._retrieve(request.question, request)
        retrieved = perf_counter()
        generated = await self.generator.generate(request.question, [r.passage for r in results])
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
