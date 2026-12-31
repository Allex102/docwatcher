"""One optional, schema-constrained grading call per answered question."""

import asyncio
from statistics import mean

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from docwatcher.dto.rag import RAGRun
from docwatcher.exceptions import AppError, LLMUnavailable
from docwatcher.rag.generation import Generator
from docwatcher.rag.prompts import grading_messages

from .dto import Metrics
from .metrics import answer_claims


class GradingContextLimit(AppError):
    status_code = 422
    code = "grading_context_limit"
    detail = "Claims and quotes exceed the grading context window"


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    supported: list[bool] = Field(min_length=1, max_length=8)
    relevant: list[bool] = Field(min_length=1, max_length=8)


async def grade(generator: Generator, question: str, run: RAGRun, scores: Metrics) -> Metrics:
    if scores.refusal_accuracy is not None or run.answer.insufficient_context:
        return scores
    claims = answer_claims(run.answer)
    if not claims or len(claims) != len(run.answer.sources):
        raise LLMUnavailable
    pairs = [
        {"claim": claim, "quote": source.quote}
        for claim, source in zip(claims, run.answer.sources, strict=True)
    ]
    messages = grading_messages(question, pairs)
    try:
        async with asyncio.timeout(generator.timeout), generator.slot:
            if await generator.model.count_tokens(messages) > generator.budget:
                raise GradingContextLimit
            output = await generator.model.complete(messages, Verdict.model_json_schema())
        if output.finish_reason != "stop":
            raise LLMUnavailable
        verdict = Verdict.model_validate_json(output.content)
    except (TimeoutError, ValidationError) as error:
        raise LLMUnavailable from error
    if len(verdict.supported) != len(claims) or len(verdict.relevant) != len(claims):
        raise LLMUnavailable
    return scores.model_copy(
        update={
            "faithfulness": mean(map(int, verdict.supported)),
            "answer_relevancy": mean(map(int, verdict.relevant)),
        }
    )
