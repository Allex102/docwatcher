import asyncio
import json
from typing import Protocol

import httpx

from docwatcher.config import Settings
from docwatcher.exceptions import LLMUnavailable
from docwatcher.schemas import Answer, Citation, Completion, Passage

from .prompts import Prompt


class Generator(Protocol):
    async def generate(self, question: str, passages: list[Passage]) -> Answer: ...


def abstain() -> Answer:
    return Answer(
        answer="В документах недостаточно информации для ответа.",
        sources=[],
        insufficient_context=True,
    )


def validate_answer(raw: str, context: list[Passage]) -> Answer:
    try:
        completion = Completion.model_validate_json(raw)
    except ValueError:
        return abstain()
    if not completion.claims:
        return abstain()
    sources = []
    lines = []
    for number, claim in enumerate(completion.claims, 1):
        if claim.source > len(context):
            return abstain()
        source = context[claim.source - 1]
        if claim.quote not in source.content:
            return abstain()
        sources.append(Citation(**source.model_dump(exclude={"content"}), quote=claim.quote))
        lines.append(f"{claim.text} [{number}]")
    return Answer(answer="\n".join(lines), sources=sources, insufficient_context=False)


def prompt(question: str, context: list[Passage]) -> str:
    return json.dumps(
        {
            "question": question,
            "passages": [{"source": i, "content": p.content} for i, p in enumerate(context, 1)],
        },
        ensure_ascii=False,
    )


class LlamaCpp:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self.slot = asyncio.Semaphore(1)

    async def fit(self, question: str, passages: list[Passage]) -> list[Passage]:
        # Reserve space for the Qwen chat template in addition to generated tokens.
        budget = self.settings.llm_context_size - self.settings.llm_max_tokens - 128
        context: list[Passage] = []
        for passage in passages:
            content = passage.content
            while content:
                candidate = passage.model_copy(update={"content": content})
                payload = Prompt.SYSTEM + "\n" + prompt(question, [*context, candidate])
                response = await self.client.post("/tokenize", json={"content": payload})
                tokens = response.raise_for_status().json()["tokens"]
                if not isinstance(tokens, list) or not tokens:
                    raise LLMUnavailable
                if len(tokens) <= budget:
                    context.append(candidate)
                    break
                if context or len(content) <= 64:
                    return context
                content = content[: len(content) // 2]
            if content != passage.content:
                break
        return context

    async def generate(self, question: str, passages: list[Passage]) -> Answer:
        if not passages:
            return abstain()
        try:
            async with asyncio.timeout(self.settings.llm_timeout), self.slot:
                context = await self.fit(question, passages)
                if not context:
                    return abstain()
                response = await self.client.post(
                    "/v1/chat/completions",
                    json={
                        "model": self.settings.llm_model,
                        "messages": [
                            {"role": "system", "content": Prompt.SYSTEM},
                            {"role": "user", "content": prompt(question, context)},
                        ],
                        "temperature": 0,
                        "max_tokens": self.settings.llm_max_tokens,
                        "chat_template_kwargs": {"enable_thinking": False},
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "grounded_answer",
                                "strict": True,
                                "schema": Completion.model_json_schema(),
                            },
                        },
                    },
                )
                choice = response.raise_for_status().json()["choices"][0]
                if choice["finish_reason"] != "stop":
                    return abstain()
                return validate_answer(choice["message"]["content"], context)
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise LLMUnavailable from exc
