from datetime import UTC, datetime
from uuid import uuid4

from docwatcher.dto.search import Answer, Citation
from docwatcher.rag.mappers import map_history, map_turn
from docwatcher.schemas import rag_mappers
from tests.support.rag_samples import passage


def test_history_reconstructs_links_from_ids_for_old_and_new_turns() -> None:
    item = passage()
    citation = Citation(**item.model_dump(exclude={"content"}), quote=item.content)
    answer = Answer(answer="Ответ [1]", sources=[citation], insufficient_context=False)
    turn = map_turn(uuid4(), uuid4(), "Вопрос", {item.document_id}, answer)
    turn.id, turn.created_at = uuid4(), datetime.now(UTC)
    expected = f"/api/v1/documents/{item.document_id}/versions/{item.version}/download"
    assert rag_mappers.passage(item).download_url == expected
    assert turn.response == rag_mappers.answer(answer).model_dump(mode="json")
    for stored in (expected, "https://example.org/stale", None):
        record = turn.response["sources"][0]
        if stored is None:
            record.pop("download_url")
        else:
            record["download_url"] = stored
        history = rag_mappers.history(map_history(turn))
        assert history.response == rag_mappers.answer(answer)
        assert history.response.sources[0].download_url == expected
        assert "content" not in history.response.sources[0].model_dump()
