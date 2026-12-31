"""HTTP adapter for the configured local llama.cpp server."""

import json

import httpx

from docwatcher.config import Settings
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.contracts import Timings, Usage
from docwatcher.llm.planner import Plan, ToolCall, ToolMessages, ToolSchemas
from docwatcher.llm.progress import listener, notify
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

    async def _stream(self, payload: dict[str, object]) -> Generation:
        parts: list[str] = []
        reason = None
        usage = Usage()
        timings = Timings()
        async with self.client.stream(
            "POST",
            "/v1/chat/completions",
            json={**payload, "stream": True, "stream_options": {"include_usage": True}},
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    raise LLMUnavailable
                data = line[5:].strip()
                if data == "[DONE]":
                    if not reason:
                        raise LLMUnavailable
                    return Generation(
                        "".join(parts),
                        reason,
                        usage.prompt_tokens,
                        usage.completion_tokens,
                        timings.predicted_per_second,
                    )
                event = json.loads(data)
                if event.get("usage"):
                    usage = Usage.model_validate(event["usage"])
                if event.get("timings"):
                    timings = Timings.model_validate(event["timings"])
                choices = event["choices"]
                if choices == [] and event.get("usage"):
                    continue
                choice = choices[0]
                if reason is not None:
                    raise LLMUnavailable
                content = choice["delta"].get("content")
                if content:
                    if not isinstance(content, str):
                        raise LLMUnavailable
                    parts.append(content)
                    if len(parts) == 1 or len(parts) % 8 == 0:
                        notify("delta", len(parts))
                reason = choice.get("finish_reason")
        raise LLMUnavailable

    async def complete(self, messages: Messages, schema: dict[str, object]) -> Generation:
        payload = {
            **self._chat(messages),
            "model": self.settings.llm_model,
            "temperature": 0,
            "max_tokens": self.settings.llm_max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "grounded_answer", "strict": True, "schema": schema},
            },
        }
        try:
            if listener.get() is not None:
                result = await self._stream(payload)
            else:
                response = await self.client.post("/v1/chat/completions", json=payload)
                body = response.raise_for_status().json()
                choice = body["choices"][0]
                usage = Usage.model_validate(body.get("usage") or {})
                timings = Timings.model_validate(body.get("timings") or {})
                result = Generation(
                    content=choice["message"]["content"],
                    finish_reason=choice["finish_reason"],
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    tokens_per_second=timings.predicted_per_second,
                )
            tracing.usage(
                "generation",
                self.settings.llm_model,
                result.prompt_tokens,
                result.completion_tokens,
            )
            return result
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ) as exc:
            raise LLMUnavailable from exc
