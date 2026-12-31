from dataclasses import dataclass
from time import perf_counter
from uuid import UUID

from docwatcher import __version__
from docwatcher.auth.access import Authorized
from docwatcher.dto.rag import Result
from docwatcher.exceptions import ContextChanged, DocumentNotFound
from docwatcher.rag.use_cases import RAGUseCases

from .dto import CaseResult, EvaluationBatch, EvaluationResult, Report
from .judge import grade
from .metrics import evaluate, summarize


@dataclass(frozen=True)
class EvaluationUseCases:
    access: Authorized
    rag: RAGUseCases

    async def run(self, batch: EvaluationBatch) -> EvaluationResult:
        options = batch.options
        settings = self.rag.retrieval.docs.settings
        expected = {doc for case in batch.cases for doc in case.relevant_document_ids}
        if options.document_id:
            expected.add(options.document_id)
        async with self.access.admin() as (tx, actor):
            references = await tx.rag(actor, settings).reference_runs(options, expected)
            if references.keys() != expected:
                raise DocumentNotFound

        # No open transaction while calling the planner, vector store or LLM.
        # Each case goes through normal membership checks and the chat quota.
        rows = []
        evidence: dict[UUID, Result] = {}
        for case in batch.cases:
            started = perf_counter()
            run = await self.rag.run(options.question(case.question), save_history=False)
            elapsed = round((perf_counter() - started) * 1000)
            for item in (*run.ranked, *run.included):
                old = evidence.setdefault(item.hit.id, item)
                if old.hit.payload != item.hit.payload:
                    raise ContextChanged
            grading_started = perf_counter()
            metrics = evaluate(case, run, options.top_k)
            if batch.grading == "llm":
                metrics = await grade(self.rag.generator, case.question, run, metrics)
            rows.append(
                CaseResult(
                    name=case.name,
                    metrics=metrics,
                    grading_ms=round((perf_counter() - grading_started) * 1000),
                    reason=run.answer.reason,
                    elapsed_ms=elapsed,
                )
            )

        threshold = settings.rag_min_score if options.min_score is None else options.min_score
        report = Report(
            dataset=batch.dataset,
            grading=batch.grading,
            version=__version__,
            llm_model=settings.llm_model,
            llm_context_size=settings.llm_context_size,
            llm_max_tokens=settings.llm_max_tokens,
            reranker_model=(
                f"{settings.reranker_model}@{settings.reranker_revision}"
                if options.rerank
                else None
            ),
            embedding_model=settings.model_version,
            mode=options.mode,
            top_k=options.top_k,
            min_score=None if options.mode == "keyword" else threshold,
            rerank=options.rerank,
            agentic=options.agentic,
            extractive=options.extractive,
            metrics=summarize([row.metrics for row in rows]),
            cases=rows,
        )
        async with self.access.admin() as (tx, actor):
            documents = await tx.rag(actor, settings).validate_context(
                options, list(evidence.values()), references=references
            )
            result = await tx.evaluations.save(actor, documents, report)
            tx.audit.by(actor, "evaluation.completed", resource=result.id)
            return result

    async def results(
        self, limit: int, offset: int, dataset: str | None = None
    ) -> list[EvaluationResult]:
        async with self.access.admin() as (tx, actor):
            return await tx.evaluations.history(actor, limit, offset, dataset)
