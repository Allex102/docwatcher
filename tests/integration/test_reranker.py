"""Exercise the actual TEI /rerank contract without requiring Qwen or an index."""

import os
from time import perf_counter

import httpx
import pytest

from docwatcher.config import Settings
from docwatcher.infrastructure.tei import TEIReranker
from tests.support.rag_samples import result


@pytest.mark.skipif(os.getenv("RUN_RERANK_TESTS") != "1", reason="Requires the TEI reranker")
async def test_advanced_reranker(capsys: pytest.CaptureFixture[str]) -> None:
    config = Settings()
    texts = [
        "Ночью ожидается дождь и сильный ветер.",
        "Для входа в систему требуется одноразовый код.",
        "Ежегодный оплачиваемый отпуск составляет 37 календарных дней.",
    ]
    items = [result(text) for text in texts]
    query = "Сколько дней длится ежегодный оплачиваемый отпуск?"
    async with httpx.AsyncClient(
        base_url=str(config.reranker_url), timeout=config.reranker_timeout, trust_env=False
    ) as client:
        ranker = TEIReranker(client, config.reranker_timeout)
        for label, batch in [
            ("short", items),
            ("long", [*items, result("Плановое обслуживание оборудования. " * 200)]),
        ]:
            start = perf_counter()
            ranked = await ranker.rank(query, batch)
            elapsed = (perf_counter() - start) * 1000
            with capsys.disabled():
                print(
                    f"\nTEI rerank {label}: {elapsed:.1f} ms, scores={[round(h.score, 4) for h in ranked]}"
                )
            assert {h.id for h in ranked} == {item.hit.id for item in batch}
            assert all(h.score_type == "rerank" for h in ranked)
            assert ranked[0].id == items[2].hit.id
            assert ranked[0].score > ranked[1].score
