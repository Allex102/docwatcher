import asyncio

from docwatcher.config import Settings
from docwatcher.dto.rag import GeneratedAnswer, Neighbors
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.provider import LanguageModel
from docwatcher.schemas import Completion, Passage

from .citations import abstain, validate_answer
from .context import fit_context
from .prompts import messages
from .timing import measure


class Generator:
    def __init__(self, model: LanguageModel, settings: Settings):
        self.model = model
        self.budget = settings.llm_context_size - settings.llm_max_tokens
        self.timeout = settings.llm_timeout
        self.slot = asyncio.Semaphore(1)

    async def generate(
        self,
        question: str,
        passages: list[Passage],
        *,
        extractive: bool = False,
        adjacent: Neighbors | None = None,
        timings: dict[str, float] | None = None,
    ) -> GeneratedAnswer:
        if not passages:
            return GeneratedAnswer(abstain("no_results"), [])
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                with measure(timings, "context_build_ms"):
                    context = await fit_context(
                        self.model, question, passages, self.budget, adjacent=adjacent
                    )
                if not context:
                    return GeneratedAnswer(abstain("context_limit"), [])
                with measure(timings, "llm_ms"):
                    output = await self.model.complete(
                        messages(question, context), Completion.model_json_schema()
                    )
        except TimeoutError as exc:
            raise LLMUnavailable from exc
        if output.finish_reason == "length":
            answer = abstain("generation_limit")
        elif output.finish_reason != "stop":
            answer = abstain("invalid_response")
        else:
            answer = validate_answer(output.content, context, extractive=extractive)
        return GeneratedAnswer(answer, context, output)
