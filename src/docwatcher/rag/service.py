import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

from docwatcher.agents.enums import StopReason
from docwatcher.agents.metrics import AgentRun
from docwatcher.documents.service import DocumentService
from docwatcher.dto import Result
from docwatcher.exceptions import LLMUnavailable, SearchUnavailable
from docwatcher.schemas import Answer, Filters, HistoryItem, Hit, Passage, Question, Search

from .citations import abstain
from .fusion import reciprocal_rank_fusion
from .generation import Generator
from .query import keyword_queries, preprocess
from .repository import RAGRepository
from .reranking import MAX_CANDIDATES, Reranker
from .retrieval import Retriever
from .timing import measure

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

    async def retrieve(
        self, query: str, filters: Filters, timings: dict[str, float], *, version: int | None = None
    ) -> list[Result]:
        with measure(timings, "query_rewriting_ms"):
            query = preprocess(query)
            terms = keyword_queries(query) if filters.mode != "semantic" else []
        limit = filters.top_k * 3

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

        async with self.transaction() as repo:
            results = await repo.hydrate(filters, candidates)

        if not filters.rerank or not results:
            return results[: filters.top_k]
        if self.reranker is None:
            raise SearchUnavailable
        # Cross-encoder sees only authorized text. Release the connection during inference
        # and recheck permissions and generations before returning any text.
        with measure(timings, "reranking_ms"):
            ranked = await self.reranker.rank(query, results[: min(limit, MAX_CANDIDATES)])
        async with self.transaction() as repo:
            current = await repo.hydrate(filters, ranked)
        return current[: filters.top_k]

    async def search(self, request: Search) -> list[Passage]:
        timings: dict[str, float] = {}
        with measure(timings, "retrieval_ms"):
            results = await self.retrieve(request.query, request, timings)
        logger.info(
            json.dumps(
                {
                    "event": "search_completed",
                    "mode": request.mode,
                    "rerank": request.rerank,
                    "retrieved_chunks": len(results),
                    **timings,
                }
            )
        )
        return [r.passage for r in results]

    async def answer(self, request: Question) -> Answer:
        run = AgentRun()
        if not request.agentic:
            return await self._answer(request, run)
        # One deadline from membership check through planning, generation and
        # history. The generator's own safety timeout cannot extend this one.
        deadline = asyncio.timeout(self.generator.timeout)
        try:
            async with deadline:
                return await self._answer(request, run)
        except TimeoutError as exc:
            if not deadline.expired():
                raise
            run.stop_reason = run.stop_reason or StopReason.TIMEOUT
            logger.warning(json.dumps({"event": "rag_agent_timeout", **run.fields()}))
            raise LLMUnavailable from exc

    async def _answer(self, request: Question, run: AgentRun) -> Answer:
        started = perf_counter()
        timings: dict[str, float] = {}
        if request.agentic:
            from docwatcher.agents.graph import retrieve as agent_retrieve

            with measure(timings, "agent_ms"):
                results = await agent_retrieve(self, request, timings, run)
        else:
            results = await self.retrieve(request.question, request, timings)
        adjacent = None
        if any(r.chunk_count > 1 for r in results):
            async with self.transaction() as repo:
                adjacent = await repo.context_neighbors(request, results)
        retrieved = perf_counter()
        generated = await self.generator.generate(
            request.question,
            [r.passage for r in results],
            extractive=request.extractive,
            adjacent=adjacent,
            timings=timings,
        )
        if (
            request.compare_versions
            and not generated.answer.insufficient_context
            and {s.version for s in generated.answer.sources} != set(request.compare_versions)
        ):
            generated.answer = abstain("insufficient_evidence")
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
                    **timings,
                    "mode": request.mode,
                    "rerank": request.rerank,
                    "extractive": request.extractive,
                    "agentic": request.agentic,
                    **run.fields(),
                    "generation_calls": generated.tokens.calls,
                    "generation_prompt_tokens": generated.tokens.prompt,
                    "generation_completion_tokens": generated.tokens.completion,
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
                    "conflict_review": generated.review_status,
                }
            )
        )
        return generated.answer

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        async with self.transaction() as repo:
            return await repo.history(limit, offset)
