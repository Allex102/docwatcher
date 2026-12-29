"""HTTP adapter for the configured local llama.cpp server."""

import json

import httpx

from docwatcher.config import Settings
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.contracts import Timings, Usage
from docwatcher.llm.planner import Plan, ToolCall, ToolMessages, ToolSchemas
from docwatcher.llm.provider import Generation, Messages
from docwatcher.observability import tracing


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

    async def plan(self, messages: ToolMessages, tools: ToolSchemas) -> Plan | None:
        """One sequential tool decision. Never return free-form planner text."""
        payload = {
            "model": self.settings.llm_model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "parallel_tool_calls": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "temperature": 0,
            "max_tokens": 256,
        }
        try:
            # /apply-template on older servers omits tool definitions. Account for
            # the full conversation and reserve space for template and completion.
            response = await self.client.post(
                "/tokenize",
                json={
                    "content": json.dumps(payload, ensure_ascii=False),
                    "add_special": False,
                    "parse_special": False,
                },
            )
            tokens = response.raise_for_status().json()["tokens"]
            if not isinstance(tokens, list) or not tokens:
                raise LLMUnavailable
            if len(tokens) + 512 > self.settings.llm_context_size:
                return None
            response = await self.client.post("/v1/chat/completions", json=payload)
            body = response.raise_for_status().json()
            choice = body["choices"][0]
            usage = Usage.model_validate(body.get("usage") or {})
            tracing.usage(
                "planner", self.settings.llm_model, usage.prompt_tokens, usage.completion_tokens
            )
            calls = choice["message"].get("tool_calls")
            if choice["finish_reason"] == "stop" and not calls:
                return Plan(None, usage)
            if (
                choice["finish_reason"] != "tool_calls"
                or not isinstance(calls, list)
                or len(calls) != 1
            ):
                raise LLMUnavailable
            return Plan(ToolCall.model_validate(calls[0]), usage)
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ) as exc:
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
            tracing.usage(
                "generation", self.settings.llm_model, usage.prompt_tokens, usage.completion_tokens
            )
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
