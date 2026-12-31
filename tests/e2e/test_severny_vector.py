"""Optional regression corpus. Read the user-supplied ZIP in memory, never extract it."""

import os
import sys
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest

from docwatcher.config import Settings
from docwatcher.documents.validation import inspect_file
from docwatcher.ingestion.text import extract, split_pages
from docwatcher.schemas import Answer
from tests.support.jwt_api import authenticated_api
from tests.support.rag_upload import upload, wait_indexed

ARCHIVE = os.getenv("SEVERNY_VECTOR_ZIP")
pytestmark = pytest.mark.skipif(not ARCHIVE, reason="Set SEVERNY_VECTOR_ZIP to the 100 DOCX corpus")
CHECKED_DOCUMENTS = (1, 11, 44, 94)
type Corpus = dict[int, tuple[str, bytes, str]]


@pytest.fixture(scope="module")
def documents() -> Corpus:
    assert ARCHIVE
    source = BytesIO(sys.stdin.buffer.read()) if ARCHIVE == "-" else Path(ARCHIVE)
    docs: Corpus = {}
    with ZipFile(source) as archive:
        files = [entry for entry in archive.infolist() if entry.filename.lower().endswith(".docx")]
        assert len(files) == 100 and sum(f.file_size for f in files) <= 64 * 1024**2
        for entry in files:
            name = Path(entry.filename).name
            number = int(name.split("_")[0])
            data = archive.read(entry)
            inspect_file(name, BytesIO(data))
            (chunk,) = split_pages(uuid4(), extract(name, data), 1000, 150)
            assert f"СВ-{number:03}" in chunk.content, name
            docs[number] = name, data, chunk.content
    assert set(docs) == set(range(1, 101))
    return docs


def test_severny_extraction(documents: Corpus) -> None:
    for number, fact in [
        (1, "85 000 рублей"),
        (11, "96 000 рублей"),
        (44, "одного рабочего дня"),
        (94, "«ИТ-отдел»"),
    ]:
        assert fact in documents[number][2]


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires ingestion and vectors")
async def test_severny_corpus(documents: Corpus) -> None:
    config = Settings()
    # The test makes at least 300 requests including teardown, plus indexing polls.
    config = config.model_copy(update={"api_requests_per_minute": 1500})
    async with authenticated_api(config) as (api, cleanup, _):
        quick = os.getenv("SEVERNY_QUICK") == "1"
        ids = {
            i: await upload(api, cleanup, name, data)
            for i, (name, data, _) in documents.items()
            if not quick or i in CHECKED_DOCUMENTS
        }
        for doc in ids.values():
            await wait_indexed(api, doc)
        print(f"Indexed {len(ids)} DOCX")
        for number in CHECKED_DOCUMENTS:
            query = documents[number][2].splitlines()[2]
            response = await api.post(
                "/search", json={"document_id": str(ids[number]), "query": query, "min_score": -1}
            )
            (hit,) = response.raise_for_status().json()
            assert hit["document_id"] == str(ids[number]) and hit["content"] == documents[number][2]
        if os.getenv("RUN_LLM_TESTS") != "1":
            return

        cases = [
            (
                94,
                "Перечисли ключевые требования, сроки и ответственных, указанных в документе.",
                "ИТ-отдел",
                False,
            ),
            (94, "Кратко изложи основные положения документа.", "ИТ-отдел", True),
            (
                44,
                "В какой срок исполнитель уведомляет руководителя о нарушении сроков?",
                "одного рабочего дня",
                False,
            ),
            (1, "Каковы фактические расходы по отчёту?", "85 000 рублей", False),
            (11, "Какой предельный объём расходов установлен приказом?", "96 000 рублей", False),
        ]
        failures = []
        for number, question, fact, summary in cases:
            case = f"СВ-{number:03} summary={summary}"
            result = await api.post(
                "/chat/completions",
                json={
                    "question": question,
                    "document_id": str(ids[number]),
                    "summarize": summary,
                    "mode": "hybrid",
                    "rerank": not summary,
                    "agentic": not summary,
                },
            )
            answer = Answer.model_validate(result.raise_for_status().json())
            if answer.insufficient_context or answer.has_conflict:
                failures.append(
                    f"{case} reason={answer.reason} citation_issue={answer.citation_issue} conflict={answer.has_conflict}"
                )
                continue
            if not answer.sources or not all(
                s.document_id == ids[number]
                and s.score_type == "document"
                and s.quote in documents[number][2]
                for s in answer.sources
            ):
                failures.append(f"{case} incorrect_source")
                continue
            if not any(fact in s.quote for s in answer.sources):
                failures.append(f"{case} missing_fact={fact}")
                continue
            print(f"{case} citations={len(answer.sources)} OK")
        comparison = await api.post(
            "/chat/completions",
            json={
                "question": "Сравни требования к резервному копированию в документах СВ-044 и СВ-094. "
                "Укажи ответственных, сроки исполнения и различия.",
                "document_ids": [str(ids[44]), str(ids[94])],
                "mode": "hybrid",
                "rerank": True,
                "agentic": True,
            },
        )
        answer = Answer.model_validate(comparison.raise_for_status().json())
        expected = {ids[44]: ("одного рабочего дня", 44), ids[94]: ("ИТ-отдел", 94)}
        if answer.insufficient_context or answer.has_conflict:
            failures.append(f"comparison reason={answer.reason} conflict={answer.has_conflict}")
        elif any(
            s.document_id not in expected
            or s.score_type != "document"
            or s.quote not in documents[expected[s.document_id][1]][2]
            for s in answer.sources
        ):
            failures.append("comparison incorrect_source")
        else:
            for doc, (fact, num) in expected.items():
                if not any(s.document_id == doc and fact in s.quote for s in answer.sources):
                    failures.append(f"comparison СВ-{num:03} missing_fact={fact}")
        print(f"СВ-044 + СВ-094 citations={len(answer.sources)}")
        assert not failures, failures
