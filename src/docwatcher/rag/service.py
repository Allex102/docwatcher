import json
import logging
from time import perf_counter

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from docwatcher.documents.service import DocumentService
from docwatcher.schemas import Answer, HistoryItem, Passage, Question, Search

from .repository import RAGRepository
from .generation import Generator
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

    async def search(self, request: Search) -> list[Passage]:
        results = await self.retriever.search(self.docs, request.query, request)
        return [r.passage for r in results]

    async def answer(self, request: Question) -> Answer:
        started = perf_counter()
        results = await self.retriever.search(self.docs, request.question, request)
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
                }
            )
        )
        return generated.answer

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        return await repository.history(self.docs, limit, offset)
