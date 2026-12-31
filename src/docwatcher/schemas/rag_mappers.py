from docwatcher.dto import search
from docwatcher.rag.serialization import download_url, serialize_answer

from .rag import Answer, HistoryItem, Passage


def passage(data: search.Passage) -> Passage:
    return Passage(**data.model_dump(), download_url=download_url(data))


def answer(data: search.Answer) -> Answer:
    return Answer.model_validate(serialize_answer(data))


def history(data: search.HistoryItem) -> HistoryItem:
    return HistoryItem(
        id=data.id,
        created_at=data.created_at,
        reply_to=data.reply_to,
        question=data.question,
        response=answer(data.response),
    )
