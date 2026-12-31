import asyncio
import json
import logging
from dataclasses import dataclass
from time import perf_counter
from uuid import UUID

from docwatcher.agents.enums import StopReason
from docwatcher.agents.metrics import AgentRun
from docwatcher.dto.rag import GeneratedAnswer, Neighbors, RAGRun, Result
from docwatcher.dto.search import Answer, HistoryItem, Passage, Question, Search
from docwatcher.exceptions import ContextChanged, LLMUnavailable
from docwatcher.llm.progress import notify

from .citations import abstain
from .context import passage_neighbors, select_evidence
from .generation import Generator
from .service import RetrievalService
from .timing import measure

logger = logging.getLogger("docwatcher.requests.rag")


@dataclass(frozen=True)
class RAGUseCases:
    retrieval: RetrievalService
    generator: Generator
    request_started: float | None = None

    async def search(self, request: Search) -> list[Passage]:
        await self.retrieval.check_access("search")
        timings: dict[str, float] = {}
        with measure(timings, "retrieval_ms"):
            results = await self.retrieval.retrieve(request.query, request, timings)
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
        return (await self.run(request, save_history=True)).answer

    async def run(self, request: Question, *, save_history: bool) -> RAGRun:
        run = AgentRun()
        if not request.agentic:
            return await self._answer(request, run, save_history)
        # Include HTTP setup and the first membership check in the same budget.
        remaining: float = self.generator.timeout
        if self.request_started is not None:
            remaining -= perf_counter() - self.request_started
        if remaining > 0:
            deadline = asyncio.timeout(remaining)
            try:
                async with deadline:
                    return await self._answer(request, run, save_history)
            except TimeoutError:
                if not deadline.expired():
                    raise
        run.stop_reason = run.stop_reason or StopReason.TIMEOUT
        logger.warning(json.dumps({"event": "rag_agent_timeout", **run.fields()}))
        raise LLMUnavailable

    async def _answer(self, request: Question, run: AgentRun, save_history: bool) -> RAGRun:
        started = self.request_started if self.request_started is not None else perf_counter()
        timings: dict[str, float] = {}
        await self.retrieval.check_access("chat")
        if request.document_ids:
            # Don't answer a comparison silently missing an inaccessible or unindexed file.
            available = await self.retrieval.catalog(request, None, versions=False)
            if {doc for doc, *_ in available} != set(request.document_ids):
                raise ContextChanged
        original = request
        if request.reply_to:
            notify("memory")
            with measure(timings, "memory_ms"):
                history = await self.conversation(request.reply_to, limit=3)
                question = await self.generator.standalone(request.question, history)
                request = request.model_copy(update={"question": question})
        notify("search")
        prepared = None
        adjacent = None
        results: list[Result] = []
        # Evaluation measures the ranking itself, even with a document filter.
        if request.whole_document and (save_history or request.summarize):
            with measure(timings, "document_ms"):
                async with self.retrieval.transaction() as repo:
                    results = await repo.document_chunks(request)
                counts = {r.passage.document_id: r.chunk_count for r in results}
                if (
                    counts
                    and len(results) == sum(counts.values())
                    and (not request.document_ids or set(counts) == set(request.document_ids))
                ):
                    prepared = await self.generator.prepare_document(
                        request.question, [r.passage for r in results], summarize=request.summarize
                    )
        direct = prepared is not None or request.summarize
        if direct:
            ranked = results
        else:
            ranked, results, adjacent = await self._search_evidence(request, run, timings)
        retrieved = perf_counter()
        if request.summarize and prepared is None:
            generated = GeneratedAnswer(abstain("context_limit" if results else "no_results"), [])
        else:
            notify("generation")
            generated = await self.generator.generate(
                request.question,
                [r.passage for r in results],
                prepared=prepared,
                summarize=request.summarize,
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
        evidence = [r for r in results if r.passage.chunk_id in included]
        notify("validation")
        turn_id = None
        if save_history:
            async with self.retrieval.transaction() as repo:
                turn_id = await repo.save_turn(original, evidence, generated.answer)
        usage = generated.generation
        logger.info(
            json.dumps(
                {
                    "event": "rag_completed" if save_history else "evaluation_case_completed",
                    **timings,
                    "mode": request.mode,
                    "rerank": request.rerank,
                    "extractive": request.extractive,
                    "agentic": request.agentic,
                    "summarize": request.summarize,
                    "retrieval_strategy": "document" if direct else "search",
                    "citation_retry": generated.retry_issue,
                    "citation_issue": generated.answer.citation_issue,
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
        return RAGRun(generated.answer, ranked, generated.context, evidence, turn_id)

    async def _search_evidence(
        self, request: Question, run: AgentRun, timings: dict[str, float]
    ) -> tuple[list[Result], list[Result], Neighbors | None]:
        if request.agentic:
            from docwatcher.agents.graph import retrieve as agent_retrieve

            with measure(timings, "agent_ms"):
                results = await agent_retrieve(
                    self.retrieval, self.generator, request, timings, run, access_checked=True
                )
        else:
            results = await self.retrieval.retrieve(request.question, request, timings)
        ranked = results[: request.top_k]
        adjacent = None
        if any(r.chunk_count > 1 for r in results):
            adjacent = await self.retrieval.context_neighbors(request, results)
        if not request.agentic:
            # Unselected hits may still contain the boundary of a selected fact.
            adjacent = passage_neighbors((r.passage for r in results), adjacent)
            results = [r for r, _ in select_evidence(results, adjacent, request.top_k)]
        return ranked, results, adjacent

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        async with self.retrieval.transaction() as repo:
            return await repo.history(limit, offset)

    async def conversation(self, turn_id: UUID, limit: int = 20) -> list[HistoryItem]:
        async with self.retrieval.transaction() as repo:
            return await repo.conversation(turn_id, limit)
