import json
import os
from uuid import UUID, uuid4

import pytest

from docwatcher.llm.provider import Generation
from docwatcher.models import Document, DocumentChunk, DocumentVersion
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


async def test_selected_document_bypasses_ranking_and_checks_acl(
    corpus: Corpus, sharing: Sharing
) -> None:
    owner, viewer, policy, _ = sharing
    grant = f"documents/{policy}/acl/user/{viewer.user_id}"
    auth, guest = headers(owner), headers(viewer)
    path = "chat/completions"
    payload = {"question": "Перечисли ключевые требования к", "document_id": str(policy)}
    assert (await corpus.api.put(grant, headers=auth)).status_code == 204
    response = await corpus.api.post(
        path, headers=guest, json={**payload, "agentic": True, "mode": "hybrid", "rerank": True}
    )
    answer = response.raise_for_status().json()
    assert answer["sources"][0]["score_type"] == "document"
    assert answer["sources"][0]["document_id"] == str(policy)
    summary = {**payload, "question": "Кратко изложи основные положения.", "summarize": True}
    response = await corpus.api.post(path, headers=guest, json=summary)
    assert response.raise_for_status().json()["sources"]
    assert "выжимку" in corpus.model.complete.call_args.args[0][0]["content"]
    corpus.vector.search.assert_not_awaited()
    corpus.ranker.rank.assert_not_awaited()
    assert (await corpus.api.delete(grant, headers=auth)).status_code == 204
    assert (await corpus.api.get("chat/history", headers=guest)).json() == []
    refused = await corpus.api.post(path, headers=guest, json=summary)
    assert refused.raise_for_status().json()["reason"] == "no_results"
    assert corpus.model.complete.await_count == 2


async def test_oversize_document_searches_but_never_summarizes_a_prefix(
    corpus: Corpus, sharing: Sharing
) -> None:
    owner, _, policy, _ = sharing
    data = {"question": "Какие правила?", "document_id": str(policy)}
    corpus.model.count_tokens.return_value = 10**8
    corpus.vector.search.return_value = []
    path = "chat/completions"
    res = await corpus.api.post(path, headers=headers(owner), json={**data, "summarize": True})
    assert res.raise_for_status().json()["reason"] == "context_limit"
    corpus.vector.search.assert_not_awaited()
    res = await corpus.api.post(path, headers=headers(owner), json=data)
    assert res.raise_for_status().json()["reason"] == "no_results"
    corpus.vector.search.assert_awaited_once()
    corpus.model.complete.assert_not_awaited()


async def test_selected_document_revoked_on_citation_retry(
    corpus: Corpus, sharing: Sharing
) -> None:
    owner, viewer, policy, _ = sharing
    grant = f"documents/{policy}/acl/user/{viewer.user_id}"
    auth, guest = headers(owner), headers(viewer)
    assert (await corpus.api.put(grant, headers=auth)).status_code == 204

    async def revoke_on_retry(*args: object) -> Generation:
        if corpus.model.complete.await_count == 1:
            return Generation(
                '{"claims":[{"source":1,"text":"Ответ","quote":"Ошибка"}],"has_conflict":false}',
                "stop",
            )
        assert (await corpus.api.delete(grant, headers=auth)).status_code == 204
        return Generation('{"ids":[1]}', "stop")

    corpus.model.complete.side_effect = revoke_on_retry
    response = await corpus.api.post(
        "chat/completions",
        headers={**guest, "Accept": "application/x-ndjson"},
        json={"question": "Краткое содержание", "document_id": str(policy), "summarize": True},
    )
    *progress, final = [json.loads(line) for line in response.text.splitlines()]
    assert [p["stage"] for p in progress] == ["search", "generation", "retry", "validation"]
    assert final["type"] == "error" and final["code"] == "context_changed"
    assert "37 календарных" not in response.text and "Ошибка" not in response.text
    assert (await corpus.api.get("chat/history", headers=guest)).json() == []


async def test_whole_document_keeps_order_and_later_pages(corpus: Corpus, sharing: Sharing) -> None:
    owner, _, policy, _ = sharing
    text = "Перед отпуском подайте заявление."
    async with corpus.factory.begin() as session:
        first = await session.get(DocumentChunk, corpus.hits[0].id)
        version = await session.get(DocumentVersion, corpus.hits[0].payload.version_id)
        assert version and first and first.document_id == policy
        version.chunk_count = 2
        session.add(
            DocumentChunk(
                id=uuid4(),
                tenant_id=first.tenant_id,
                document_id=policy,
                version=1,
                chunk_index=1,
                page_number=3,
                start_offset=0,
                end_offset=len(text),
                content=text,
                content_hash="second",
                attributes={"format": "pdf"},
            )
        )
    corpus.model.complete.return_value = Generation(
        json.dumps({"claims": [{"source": 2, "quote": text, "text": text}], "has_conflict": False}),
        "stop",
    )
    response = await corpus.api.post(
        "chat/completions",
        headers=headers(owner),
        json={"question": "Что необходимо сделать?", "document_id": str(policy), "top_k": 1},
    )
    (citation,) = response.raise_for_status().json()["sources"]
    assert citation["page_number"] == 3 and citation["quote"] == text
    prompt = json.loads(corpus.model.complete.await_args.args[0][1]["content"])
    assert [p["content"] for p in prompt["passages"]] == ["Отпуск на 37 календарных дней.", text]


@pytest.mark.parametrize("summary", [False, True])
async def test_chat_uses_selected_files_in_order(
    corpus: Corpus, sharing: Sharing, summary: bool
) -> None:
    owner, _, policy, order = sharing
    payload = {
        "document_ids": [str(order), str(policy)],
        "question": "Сопоставь сроки",
        "summarize": summary,
        "mode": "hybrid",
        "rerank": True,
        "agentic": True,
    }
    # The first response confuses the two numbers. Only verbatim excerpts can replace it.
    corpus.model.complete.side_effect = [
        Generation(
            json.dumps(
                {
                    "has_conflict": False,
                    "claims": [{"source": 1, "text": "37 дней", "quote": "147 дней"}],
                }
            ),
            "stop",
        ),
        Generation('{"ids":[1,2],"has_conflict":false}', "stop"),
    ]
    reply = await corpus.api.post("chat/completions", headers=headers(owner), json=payload)
    answer = reply.raise_for_status().json()
    assert [s["document_id"] for s in answer["sources"]] == payload["document_ids"]
    assert (
        answer["answer"]
        == "Резервные копии хранятся 147 дней. [1]\nОтпуск на 37 календарных дней. [2]"
    )
    first, second = [
        json.loads(c.args[0][1]["content"]) for c in corpus.model.complete.await_args_list
    ]
    assert [p["document"] for p in first["passages"]] == [1, 2]
    assert [p["document"] for p in second["sentences"]] == [1, 2]
    assert "99 календарных" not in str(first) + str(second)
    corpus.vector.search.assert_not_awaited()
    corpus.ranker.rank.assert_not_awaited()


async def test_attachment_access_and_history(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, order = sharing
    api, auth, guest = corpus.api, headers(owner), headers(viewer)
    path = "chat/completions"
    payload = {"document_ids": [str(policy), str(order)], "question": "Какой отпуск?"}
    grants = [f"documents/{d}/acl/user/{viewer.user_id}" for d in (policy, order)]
    assert (await api.put(grants[0], headers=auth)).status_code == 204
    denied = await api.post(path, headers=guest, json=payload)
    assert denied.status_code == 409 and denied.json()["code"] == "context_changed"
    corpus.model.complete.assert_not_awaited()
    assert (await api.put(grants[1], headers=auth)).status_code == 204
    answer = await api.post(path, headers=guest, json=payload)
    assert len(answer.raise_for_status().json()["sources"]) == 1
    assert len((await api.get("chat/history", headers=guest)).json()) == 1

    async def revoke(*args: object) -> Generation:
        assert (await api.delete(grants[1], headers=auth)).status_code == 204
        return corpus.model.complete.return_value

    corpus.model.complete.side_effect = revoke
    denied = await api.post(path, headers=guest, json=payload)
    assert denied.status_code == 409 and denied.json()["code"] == "context_changed"
    assert (await api.get("chat/history", headers=guest)).json() == []


async def test_attachment_scoped_search_filters_other_readable_files(
    corpus: Corpus, sharing: Sharing
) -> None:
    owner, _, policy, order = sharing
    # Make the third file readable and ensure even a stray vector result is excluded.
    async with corpus.factory.begin() as session:
        chunk = await session.get(DocumentChunk, corpus.hits[2].id)
        assert chunk
        doc = await session.get(Document, chunk.document_id)
        assert doc
        doc.owner_id = owner.user_id
    corpus.vector.search.return_value = [corpus.hits[2], corpus.hits[0]]
    payload = {"question": "отпуск", "document_ids": [str(policy), str(order)]}
    for filters in [{"mode": "semantic", "min_score": -1}, {"mode": "keyword", "page_from": 2}]:
        reply = await corpus.api.post(
            "chat/completions", headers=headers(owner), json={**payload, **filters}
        )
        assert reply.raise_for_status().json()["sources"][0]["document_id"] == str(policy)
        prompt = json.loads(corpus.model.complete.await_args.args[0][1]["content"])
        assert [p["content"] for p in prompt["passages"]] == ["Отпуск на 37 календарных дней."]
    assert set(corpus.vector.search.await_args.args[2]) == {
        h.payload.run_id for h in corpus.hits[:2]
    }


async def test_organization_access_and_history(corpus: Corpus, sharing: Sharing) -> None:
    owner, viewer, policy, _ = sharing
    api = corpus.api
    auth, guest = headers(owner), headers(viewer)
    change = {"document_ids": [str(policy)], "kind": "organization", "enabled": True}
    (await api.put("documents/access", headers=auth, json=change)).raise_for_status()
    corpus.vector.search.return_value = [corpus.hits[0]]
    question = {"question": "Какой отпуск?"}
    answer = await api.post("chat/completions", headers=guest, json=question)
    assert answer.raise_for_status().json()["sources"]
    assert len((await api.get("chat/history", headers=guest)).json()) == 1
    change["enabled"] = False
    (await api.put("documents/access", headers=auth, json=change)).raise_for_status()
    assert (await api.get("chat/history", headers=guest)).json() == []
    assert (await api.post("search", headers=guest, json={"query": "отпуск"})).json() == []
