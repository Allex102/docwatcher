"""Synthetic chunks and candidates for RAG tests."""

from uuid import uuid4

from docwatcher.dto import Result
from docwatcher.schemas import Hit, Passage, Payload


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


def result(content: str) -> Result:
    item = passage(content)
    return Result(
        Hit(
            id=item.chunk_id,
            score=item.score,
            payload=Payload(run_id=uuid4(), version_id=uuid4(), content_hash="hash"),
        ),
        item,
    )
