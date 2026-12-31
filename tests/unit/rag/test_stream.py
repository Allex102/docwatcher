import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import Request

from docwatcher.api.rag import _events
from docwatcher.config import Settings
from docwatcher.dto.search import Question
from docwatcher.exceptions import LLMUnavailable
from docwatcher.infrastructure.llama_cpp import LlamaCpp
from docwatcher.llm.progress import listener, notify
from docwatcher.llm.provider import Generation


@pytest.mark.parametrize("ending", ["complete", "truncated", "no_stop", "error"])
async def test_llama_stream(ending: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["stream"] is True and payload["stream_options"]["include_usage"]
        data: list[dict[str, object]] = [
            {"choices": [{"delta": {"content": "Часть"}}]},
            {"choices": [{"delta": {"content": " ответа"}}]},
        ]
        if ending != "no_stop":
            data.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        if ending == "error":
            data.append({"error": {"message": "private"}})
        data.append({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 2}})
        body = "".join("data: " + json.dumps(item) + "\n\n" for item in data)
        if ending != "truncated":
            body += "data: [DONE]\n\n"
        return httpx.Response(200, text=body)

    updates: list[tuple[str, int]] = []
    token = listener.set(lambda stage, n: updates.append((stage, n)))
    try:
        async with httpx.AsyncClient(
            base_url="http://llama", transport=httpx.MockTransport(respond)
        ) as client:
            llm = LlamaCpp(client, Settings(_env_file="env.example"))
            if ending == "complete":
                assert await llm.complete([], {}) == Generation("Часть ответа", "stop", 12, 2)
            else:
                with pytest.raises(LLMUnavailable):
                    await llm.complete([], {})
        assert updates == [("delta", 1)]
    finally:
        listener.reset(token)


async def test_disconnect_cancels_pending_generation() -> None:
    cancelled = asyncio.Event()

    async def generate(*args: object, **kwargs: object) -> None:
        notify("generation")
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    service = Mock(run=AsyncMock(side_effect=generate))
    http = Request({"type": "http", "app": Mock(state=Mock(tracer=None))})
    http.state.request_id = "test"
    events = _events(Question(question="question"), service, http)
    async with asyncio.timeout(3):
        assert json.loads(await anext(events))["stage"] == "generation"
        await events.aclose()
        assert cancelled.is_set()
