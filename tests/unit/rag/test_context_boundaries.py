import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from docwatcher.config import Settings
from docwatcher.dto import Page
from docwatcher.dto.search import Passage
from docwatcher.ingestion.text import split_pages
from docwatcher.llm.provider import Generation
from docwatcher.rag.context import fit_context
from docwatcher.rag.generation import Generator
from tests.support.rag_samples import passage


def chunks(text: str, size: int, overlap: int) -> list[Passage]:
    doc = uuid4()
    return [
        passage(c.content).model_copy(
            update={
                "document_id": doc,
                "chunk_id": c.id,
                "chunk_index": c.index,
                "start_offset": c.start,
                "end_offset": c.end,
            }
        )
        for c in split_pages(uuid4(), [Page(2, text)], size, overlap)
    ]


def reply(quote: str) -> Generation:
    claim = {"text": quote, "quote": quote, "source": 2}
    return Generation(json.dumps({"claims": [claim], "has_conflict": False}), "stop")


@pytest.mark.parametrize("extractive", [False, True])
async def test_generation_does_not_authorize_partial_quote_after_overlap(extractive: bool) -> None:
    text = "Регламент. ".ljust(994) + "Срок 37 дней."
    passages = chunks(text, 1000, 150)
    assert passages[0].content.endswith("Срок 3")
    model = Mock(
        count_tokens=AsyncMock(return_value=100),
        complete=AsyncMock(side_effect=[reply("7 дней."), reply("37 дней.")]),
    )
    generator = Generator(model, Settings(_env_file="env.example"))
    invalid = await generator.generate("Срок?", passages, extractive=extractive)
    assert invalid.answer.reason == "numeric_mismatch" and not invalid.answer.sources
    valid = await generator.generate("Срок?", passages, extractive=extractive)
    assert valid.answer.answer == "37 дней. [1]"
    first, second = valid.context
    assert first.end_offset == second.start_offset == 999
    assert first.content + second.content == text
    assert valid.answer.sources[0].chunk_id == passages[1].chunk_id
    assert passages[0].end_offset == 1000


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "fact", ["37", "−12,5%", "25.04.2026", "12 000 рублей", "17 декабря 2026", "3,5 тыс. рублей"]
)
async def test_context_retains_complete_fact_in_either_order(fact: str, reverse: bool) -> None:
    text = "x" * 70 + " " + fact + " остаток"
    passages = chunks(text, 73, 35)
    if reverse:
        passages.reverse()
    model = Mock(count_tokens=AsyncMock(return_value=10))
    context = await fit_context(model, "q", passages, 200)
    assert sum(fact in p.content for p in context) == 1
    assert all(text[p.start_offset : p.end_offset] == p.content for p in context)
    assert "".join(p.content for p in sorted(context, key=lambda p: p.start_offset)) == text


async def test_zero_overlap_cannot_invent_two_numbers() -> None:
    model = Mock(count_tokens=AsyncMock(return_value=10))
    context = await fit_context(model, "q", chunks("Срок 37 дней.", 6, 0), 200)
    assert all(not any(c.isdigit() for c in p.content) for p in context)


async def test_token_budget_does_not_leave_partial_date() -> None:
    text = "Срок ".rjust(49) + "12.03.2027"
    model = Mock(count_tokens=AsyncMock(side_effect=[500, 100]))
    (visible,) = await fit_context(model, "q", [passage(text.ljust(100))], 200)
    assert visible.end_offset == 49
    assert visible.content == text[:49]
