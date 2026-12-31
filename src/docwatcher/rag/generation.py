import asyncio
from typing import Annotated

from pydantic import BaseModel, ConfigDict, WithJsonSchema

from docwatcher.config import Settings
from docwatcher.dto.rag import GeneratedAnswer, Neighbors
from docwatcher.dto.search import Answer, HistoryItem, Passage, QueryText
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.contracts import (
    Claim,
    Completion,
    EvidenceSelection,
    MultiDocumentSelection,
    SentenceSelection,
)
from docwatcher.llm.progress import notify
from docwatcher.llm.provider import LanguageModel, TokenTotals

from .citations import abstain, selected_answer, sentence_choices, validate_answer
from .context import document_context, fit_context
from .prompts import followup_messages, messages, selection_messages, sentence_messages
from .timing import measure


class StandaloneQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Keep the NUL exclusion in server validation, outside llama.cpp's grammar.
    question: Annotated[QueryText, WithJsonSchema({"type": "string"})]


class Generator:
    def __init__(self, model: LanguageModel, settings: Settings):
        self.model = model
        self.budget = settings.llm_context_size - settings.llm_max_tokens
        self.timeout = settings.llm_timeout
        self.slot = asyncio.Semaphore(1)

    async def standalone(self, question: str, history: list[HistoryItem]) -> str:
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                while history:
                    prompt = followup_messages(question, history)
                    if await self.model.count_tokens(prompt) <= self.budget:
                        output = await self.model.complete(
                            prompt, StandaloneQuestion.model_json_schema()
                        )
                        if output.finish_reason != "stop":
                            raise LLMUnavailable
                        return StandaloneQuestion.model_validate_json(output.content).question
                    history = history[1:]
        except (ValueError, TimeoutError) as exc:
            raise LLMUnavailable from exc
        return question

    async def _review_conflict(
        self,
        question: str,
        context: list[Passage],
        raw: str,
        answer: Answer,
        extractive: bool,
        tokens: TokenTotals,
    ) -> tuple[Answer, str]:
        """Only remove redundant claims. Never let a second pass rewrite evidence."""
        prompt = selection_messages(question, answer.sources)
        if await self.model.count_tokens(prompt) > self.budget:
            return answer, "context_limit"
        review = await self.model.complete(prompt, EvidenceSelection.model_json_schema())
        tokens.add(review.prompt_tokens, review.completion_tokens)
        if review.finish_reason != "stop":
            return answer, "incomplete"
        try:
            indices = EvidenceSelection.model_validate_json(review.content).keep
        except ValueError:
            return answer, "invalid_selection"
        keep = set(indices)
        if len(keep) != len(indices) or min(keep) < 1 or max(keep) > len(answer.sources):
            return answer, "invalid_selection"
        if len(keep) == len(answer.sources):
            return answer, "unchanged"
        # A whole document can be off topic. Revalidate the subset, including
        # the requirement for distinct quotes from at least two documents.
        completion = Completion.model_validate_json(raw)
        completion.claims = [c for i, c in enumerate(completion.claims, 1) if i in keep]
        checked = validate_answer(completion.model_dump_json(), context, extractive=extractive)
        if not checked.has_conflict:
            return answer, "invalid_conflict"
        return checked, "filtered"

    async def prepare_document(
        self, question: str, passages: list[Passage], *, summarize: bool
    ) -> list[Passage] | None:
        """None denotes an oversized prompt. Never summarize a token-truncated prefix."""
        context = document_context(passages)
        if not context:
            return []
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                prompt = messages(question, context, summarize=summarize)
                return context if await self.model.count_tokens(prompt) <= self.budget else None
        except TimeoutError as exc:
            raise LLMUnavailable from exc

    async def generate(
        self,
        question: str,
        passages: list[Passage],
        *,
        extractive: bool = False,
        prepared: list[Passage] | None = None,
        summarize: bool = False,
        adjacent: Neighbors | None = None,
        timings: dict[str, float] | None = None,
    ) -> GeneratedAnswer:
        if not passages:
            return GeneratedAnswer(abstain("no_results"), [])
        retry_issue = None
        review_status = None
        tokens = TokenTotals()
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                with measure(timings, "context_build_ms"):
                    context = (
                        prepared
                        if prepared is not None
                        else await fit_context(
                            self.model, question, passages, self.budget, adjacent=adjacent
                        )
                    )
                if not context:
                    return GeneratedAnswer(abstain("context_limit"), [])
                prompt = messages(question, context, summarize=summarize)
                schema = Completion.model_json_schema()
                choices: list[Claim] = []
                multiple = len({p.document_id for p in context}) > 1
                with measure(timings, "llm_ms"):
                    for attempt in range(2):
                        output = await self.model.complete(prompt, schema)
                        tokens.add(output.prompt_tokens, output.completion_tokens)
                        if output.finish_reason == "length":
                            answer = abstain("generation_limit")
                        elif output.finish_reason != "stop":
                            answer = abstain("invalid_response")
                        elif choices:
                            answer = selected_answer(output.content, choices, context)
                        else:
                            answer = validate_answer(output.content, context, extractive=extractive)
                        numeric = multiple and answer.reason == "numeric_mismatch"
                        if attempt or (answer.reason != "invalid_citation" and not numeric):
                            break
                        # Retry within the original deadline, without replaying untrusted output.
                        if numeric or (
                            prepared is not None and answer.citation_issue == "quote_not_found"
                        ):
                            choices = sentence_choices(context)
                        if numeric and not choices:
                            break  # Only server-owned verbatim excerpts can replace a rejected number.
                        if choices:
                            prompt = sentence_messages(
                                question, choices, context, summarize=summarize
                            )
                            schema = (
                                MultiDocumentSelection if multiple else SentenceSelection
                            ).model_json_schema()
                        else:
                            prompt = messages(question, context, summarize=summarize)
                            prompt[0]["content"] += (
                                "\nИсправь ссылки. Используй только номера source из passages. "
                                "Для каждого факта скопируй короткую непрерывную цитату из content "
                                "этого source без изменений и ссылок в скобках. Если доказательств "
                                "нет, верни пустой claims. Один документ не образует конфликт."
                            )
                        if await self.model.count_tokens(prompt) > self.budget:
                            break
                        retry_issue = "numeric_mismatch" if numeric else answer.citation_issue
                        notify("retry")
                # A sentence selection already chose the evidence and has no raw claims.
                if not choices and answer.has_conflict and len(answer.sources) > 2:
                    with measure(timings, "conflict_review_ms"):
                        answer, review_status = await self._review_conflict(
                            question, context, output.content, answer, extractive, tokens
                        )
        except TimeoutError as exc:
            raise LLMUnavailable from exc
        return GeneratedAnswer(answer, context, output, review_status, tokens, retry_issue)
