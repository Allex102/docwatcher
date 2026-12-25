"""HTTP adapter for the configured local llama.cpp server."""

import httpx
from pydantic import BaseModel, Field, FiniteFloat, NonNegativeInt

from docwatcher.config import Settings
from docwatcher.exceptions import LLMUnavailable

from .provider import Generation, Messages


class Usage(BaseModel):
    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class Timings(BaseModel):
    predicted_per_second: FiniteFloat | None = Field(default=None, ge=0)


class LlamaCpp:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings
        self._has_template = True

    @staticmethod
    def _chat(messages: Messages) -> dict[str, object]:
        return {"messages": messages, "chat_template_kwargs": {"enable_thinking": False}}

    async def count_tokens(self, messages: Messages) -> int:
        try:
            if self._has_template:
                response = await self.client.post("/apply-template", json=self._chat(messages))
                if response.status_code in {404, 405}:
                    self._has_template = False
                else:
                    prompt = response.raise_for_status().json()["prompt"]
                    if not isinstance(prompt, str) or not prompt:
                        raise LLMUnavailable
            if not self._has_template:
                # Older servers can't render their chat template separately.
                prompt = "\n".join(message["content"] for message in messages)
            response = await self.client.post(
                "/tokenize",
                json={
                    "content": prompt,
                    "add_special": False,
                    "parse_special": self._has_template,
                },
            )
            tokens = response.raise_for_status().json()["tokens"]
            if not isinstance(tokens, list) or not tokens:
                raise LLMUnavailable
            return len(tokens) + (0 if self._has_template else 128)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise LLMUnavailable from exc

    async def complete(self, messages: Messages, schema: dict[str, object]) -> Generation:
        try:
            response = await self.client.post(
                "/v1/chat/completions",
                json={
                    **self._chat(messages),
                    "model": self.settings.llm_model,
                    "temperature": 0,
                    "max_tokens": self.settings.llm_max_tokens,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "grounded_answer",
                            "strict": True,
                            "schema": schema,
                        },
                    },
                },
            )
            body = response.raise_for_status().json()
            choice = body["choices"][0]
            usage = Usage.model_validate(body.get("usage") or {})
            timings = Timings.model_validate(body.get("timings") or {})
            return Generation(
                content=choice["message"]["content"],
                finish_reason=choice["finish_reason"],
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                tokens_per_second=timings.predicted_per_second,
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise LLMUnavailable from exc
