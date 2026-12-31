import json
import os
from uuid import UUID

import pytest

from docwatcher.llm.provider import Generation
from docwatcher.schemas.auth import TokenPair
from tests.support.jwt_api import headers
from tests.support.rag_corpus import Corpus

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Needs PostgreSQL"),
]

type Sharing = tuple[TokenPair, TokenPair, UUID, UUID]


async def test_personal_library(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, order = sharing
    api = corpus.api
    auth, guest = headers(owner), headers(viewer)
    grant = f"documents/{policy}/acl/user/{viewer.user_id}"
    assert (await api.put(grant, headers=auth)).status_code == 204
    path = "documents/folders"
    data = {"name": " Работа "}
    folder = (await api.post(path, headers=guest, json=data)).raise_for_status().json()
    assert folder["name"] == "Работа"
    assert (await api.post(path, headers=guest, json=data)).status_code == 409
    assert (await api.get(path, headers=auth)).json() == []
    assert (await api.get(path, headers=guest)).json() == [folder]
    prefs = f"documents/{policy}/preferences"
    move = {"folder_id": folder["id"]}
    assert (await api.patch(prefs, headers=auth, json=move)).status_code == 404
    assert (await api.patch(prefs, headers=guest, json={})).status_code == 422
    assert (await api.patch(prefs, headers=guest, json=move)).status_code == 204
    assert (await api.patch(prefs, headers=guest, json={"favorite": True})).status_code == 204
    assert (
        await api.patch(f"documents/{order}/preferences", headers=guest, json=move)
    ).status_code == 404
    params = {**move, "favorites": "true", "title": "POL"}
    (result,) = (await api.get("documents", headers=guest, params=params)).raise_for_status().json()
    assert result["id"] == str(policy) and result["favorite"]
    assert (await api.get("documents", headers=auth, params=params)).json() == []
    assert (await api.get("documents", headers=guest, params={"title": "%"})).json() == []
    folder_path = f"{path}/{folder['id']}"
    assert (await api.delete(folder_path, headers=auth)).status_code == 404
    assert (await api.delete(folder_path, headers=guest)).status_code == 204
    item = (await api.get(f"documents/{policy}", headers=guest)).json()
    assert item["favorite"] and item["folder_id"] is None
    assert (await api.delete(grant, headers=auth)).status_code == 204
    assert (await api.get("documents?favorites=true", headers=guest)).json() == []


async def test_stream_and_private_followup(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, _ = sharing
    api = corpus.api
    auth, guest = headers(owner), headers(viewer)
    grant = f"documents/{policy}/acl/user/{viewer.user_id}"
    assert (await api.put(grant, headers=auth)).status_code == 204
    corpus.vector.search.return_value = [corpus.hits[0]]
    stream = {**guest, "Accept": "application/x-ndjson"}
    path = "chat/completions"
    first = await api.post(path, headers=stream, json={"question": "Какой отпуск?"})
    assert first.headers["content-type"].startswith("application/x-ndjson"), first.text
    *progress, final = [json.loads(line) for line in first.text.splitlines()]
    assert [event["stage"] for event in progress] == ["search", "generation", "validation"]
    assert all(set(event) == {"type", "stage", "count"} for event in progress)
    assert final["type"] == "answer" and final["response"]["sources"]
    follow = {"question": "А сколько дней?", "reply_to": final["turn_id"]}
    assert (await api.post(path, headers=auth, json=follow)).status_code == 404
    assert corpus.model.complete.await_count == 1
    corpus.model.complete.return_value = Generation('{"question":"Сколько дней отпуска?"}', "stop")
    corpus.vector.search.return_value = []
    second = await api.post(path, headers=stream, json=follow)
    *progress, last = [json.loads(line) for line in second.text.splitlines()]
    assert progress[0]["stage"] == "memory"
    assert last["type"] == "answer" and last["response"]["reason"] == "no_results"
    assert corpus.vector.search.call_args.args[0] == "Сколько дней отпуска?"
    conversation = "chat/history/" + last["turn_id"]
    turns = (await api.get(conversation, headers=guest)).raise_for_status().json()
    assert [t["question"] for t in turns] == ["Какой отпуск?", "А сколько дней?"]
    assert turns[-1]["reply_to"] == final["turn_id"]
    assert (await api.get(conversation, headers=auth)).status_code == 404
    assert (await api.delete(grant, headers=auth)).status_code == 204
    assert (await api.get(conversation, headers=guest)).status_code == 404
    assert (await api.get("chat/history", headers=guest)).json() == []
    error = await api.post(path, headers=stream, json=follow)
    event = json.loads(error.text.splitlines()[-1])
    assert event["type"] == "error" and event["status"] == 404
    assert corpus.model.complete.await_count == 2


async def test_followup_rechecks_inherited_permissions(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, order = sharing
    api = corpus.api
    auth, guest = headers(owner), headers(viewer)
    grant = f"documents/{policy}/acl/user/{viewer.user_id}"
    for doc in (policy, order):
        await api.put(f"documents/{doc}/acl/user/{viewer.user_id}", headers=auth)
    corpus.vector.search.return_value = [corpus.hits[0]]
    await api.post("chat/completions", headers=guest, json={"question": "Отпуск?"})
    (turn,) = (await api.get("chat/history", headers=guest)).json()

    async def revoke(*args: object) -> Generation:
        assert (await api.delete(grant, headers=auth)).status_code == 204
        return Generation('{"question":"Сколько дней?"}', "stop")

    corpus.model.complete.side_effect = revoke
    corpus.vector.search.return_value = []
    res = await api.post(
        "chat/completions", headers=guest, json={"question": "А срок?", "reply_to": turn["id"]}
    )
    assert res.status_code == 409 and res.json()["code"] == "context_changed"
    assert (await api.get("chat/history", headers=guest)).json() == []


async def test_history_window_and_branching(corpus: Corpus) -> None:
    api, model = corpus.api, corpus.model
    corpus.vector.search.return_value = [corpus.hits[0]]
    normal = model.complete.return_value
    rewrite = Generation('{"question":"Какой отпуск?"}', "stop")
    parent = None
    ids = []
    for index in range(5):
        model.complete.side_effect = [rewrite, normal] if index else [normal]
        response = await api.post(
            "chat/completions",
            headers={"Accept": "application/x-ndjson"},
            json={"question": f"Вопрос {index}", "reply_to": parent},
        )
        final = json.loads(response.text.splitlines()[-1])
        assert final["type"] == "answer" and final["response"]["sources"]
        parent = final["turn_id"]
        ids.append(parent)
    context = json.loads(model.complete.await_args_list[-2].args[0][-1]["content"])
    assert [t["question"] for t in context["history"]] == ["Вопрос 1", "Вопрос 2", "Вопрос 3"]
    prompt = json.loads(model.complete.await_args_list[-1].args[0][-1]["content"])
    assert "history" not in prompt and prompt["question"] == "Какой отпуск?"
    model.complete.side_effect = [rewrite, normal]
    response = await api.post(
        "chat/completions",
        headers={"Accept": "application/x-ndjson"},
        json={"question": "Другая ветка", "reply_to": ids[0]},
    )
    branch = json.loads(response.text.splitlines()[-1])["turn_id"]
    turns = (await api.get("chat/history/" + branch)).raise_for_status().json()
    assert [t["id"] for t in turns] == [ids[0], branch]
    model.complete.side_effect = [Generation('{"question":""}', "stop")]
    bad = await api.post("chat/completions", json={"question": "уточнение", "reply_to": branch})
    assert bad.status_code == 503
    assert len((await api.get("chat/history")).json()) == 6
