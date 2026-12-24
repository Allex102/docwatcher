import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from docwatcher.config import Settings
from docwatcher.main import create_app
from docwatcher.rag.llm import LlamaCpp, LLMUnavailable, validate_answer
from docwatcher.rag.schemas import Passage, Question, Search


def passage(content: str = "Отпуск длится 28 дней.") -> Passage:
    return Passage(
        document_id=uuid4(),
        version=1,
        chunk_id=uuid4(),
        filename="rules.txt",
        page_number=2,
        chunk_index=0,
        start_offset=0,
        end_offset=len(content),
        download_url="/download",
        score=0.93,
        content=content,
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"source": 0},
        {"source": 2},
        {"source": True},
        {"quote": "35 дней"},
        {"quote": "   "},
        {"text": "Ответ [7]"},
        {"url": "secret"},
    ],
)
def test_invalid_citation_discards_entire_answer(invalid: dict[str, object]) -> None:
    claim = {"text": "28 дней", "source": 1, "quote": "28 дней"}
    result = validate_answer(json.dumps({"claims": [claim, {**claim, **invalid}]}), [passage()])
    assert result.insufficient_context and not result.sources and "28" not in result.answer


@pytest.mark.parametrize("raw", ["garbage", '{"claims":[]}', '{"answer":"42"}'])
def test_unsubstantiated_response(raw: str) -> None:
    assert validate_answer(raw, [passage()]).insufficient_context


def test_citation_numbers_follow_answer_order() -> None:
    first, second = passage(), passage("Нужно заявление.")
    raw = json.dumps(
        {
            "claims": [
                {"source": 2, "text": "Подайте заявление.", "quote": "Нужно заявление."},
                {"source": 1, "text": "Срок 28 дней.", "quote": "28 дней"},
            ]
        }
    )
    answer = validate_answer(raw, [first, second])
    assert answer.answer == "Подайте заявление. [1]\nСрок 28 дней. [2]"
    assert [s.chunk_id for s in answer.sources] == [second.chunk_id, first.chunk_id]
    assert answer.sources[0].page_number == 2 and "content" not in answer.sources[0].model_dump()


def test_input_limits() -> None:
    for bad in [" ", "x" * 1025, "hi\0there"]:
        with pytest.raises(ValidationError):
            Question(question=bad)
    invalid_filters: list[dict[str, object]] = [
        {"tenant_id": str(uuid4())},
        {"min_score": 1.1},
        {"top_k": 21},
        {"format": "exe"},
    ]
    for extra in invalid_filters:
        with pytest.raises(ValidationError):
            Search.model_validate({"query": "hello", **extra})
    with pytest.raises(ValidationError):
        Settings(_env_file="env.example", llm_context_size=1024, llm_max_tokens=999)


async def test_llama_token_budget_and_concurrency() -> None:
    current = 0
    config = Settings(_env_file="env.example", llm_context_size=1024, llm_max_tokens=256)

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal current
        data = json.loads(request.content)
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * len(data["content"])})
        assert data["chat_template_kwargs"]["enable_thinking"] is False
        assert data["max_tokens"] == 256
        assert data["response_format"]["type"] == "json_schema"
        content = json.loads(data["messages"][1]["content"])
        assert len(content["passages"]) == 1
        assert len(content["passages"][0]["content"]) < 900
        current += 1
        await asyncio.sleep(0.01)
        assert current == 1
        current -= 1
        raw = json.dumps({"claims": [{"source": 1, "text": "result", "quote": "suffix"}]})
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": raw}}]}
        )

    async with httpx.AsyncClient(
        base_url="http://llama", transport=httpx.MockTransport(respond)
    ) as client:
        llm = LlamaCpp(client, config)
        answers = await asyncio.gather(
            *[
                llm.generate("question", [passage("x" * 900 + "suffix"), passage()])
                for _ in range(2)
            ]
        )
        # A quote in the omitted suffix must not validate against the original chunk.
        assert all(a.insufficient_context for a in answers)


async def test_llama_unavailable() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="secret")

    async with httpx.AsyncClient(
        base_url="http://llama", transport=httpx.MockTransport(respond)
    ) as client:
        llm = LlamaCpp(client, Settings(_env_file="env.example"))
        assert (await llm.generate("q", [])).insufficient_context
        with pytest.raises(LLMUnavailable):
            await llm.generate("q", [passage()])


async def test_rag_production_rejects_dev_headers() -> None:
    app = create_app(Settings(_env_file="env.example", app_env="production"))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"X-Tenant-ID": str(uuid4()), "X-User-ID": str(uuid4())},
        ) as client,
    ):
        assert (await client.post("/api/v1/search", json={"query": "q"})).status_code == 403
        assert (
            await client.post("/api/v1/chat/completions", json={"question": "q"})
        ).status_code == 403
        assert (await client.get("/api/v1/chat/history")).status_code == 403
