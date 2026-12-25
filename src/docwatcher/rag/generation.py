import asyncio
from dataclasses import dataclass

from docwatcher.config import Settings
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.provider import Generation, LanguageModel
from docwatcher.schemas import Answer, Completion, Passage

from .citations import abstain, validate_answer
from .context import fit_context
from .prompts import messages


@dataclass
class GeneratedAnswer:
    answer: Answer
    context: list[Passage]
    generation: Generation | None = None


class Generator:
    def __init__(self, model: LanguageModel, settings: Settings):
        self.model = model
        self.budget = settings.llm_context_size - settings.llm_max_tokens
        self.timeout = settings.llm_timeout
        self.slot = asyncio.Semaphore(1)

    async def generate(self, question: str, passages: list[Passage]) -> GeneratedAnswer:
        if not passages:
            return GeneratedAnswer(abstain("no_results"), [])
        try:
            async with asyncio.timeout(self.timeout), self.slot:
                context = await fit_context(self.model, question, passages, self.budget)
                if not context:
                    return GeneratedAnswer(abstain("context_limit"), [])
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
            answer = validate_answer(output.content, context)
        return GeneratedAnswer(answer, context, output)
