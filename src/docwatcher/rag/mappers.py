from uuid import UUID

from docwatcher.dto.rag import Result
from docwatcher.dto.search import Answer, HistoryItem, Hit, Passage
from docwatcher.models import ChatTurn, DocumentChunk

from .serialization import serialize_answer


def map_result(hit: Hit, filename: str, chunk: DocumentChunk, count: int) -> Result:
    passage = Passage(
        document_id=chunk.document_id,
        version=chunk.version,
        filename=filename,
        chunk_id=chunk.id,
        chunk_index=chunk.chunk_index,
        page_number=chunk.page_number,
        start_offset=chunk.start_offset,
        end_offset=chunk.end_offset,
        content=chunk.content,
        score=hit.score,
        score_type=hit.score_type,
    )
    return Result(hit, passage, chunk_count=count)


def map_turn(
    tenant: UUID, owner: UUID, question: str, documents: set[UUID], answer: Answer
) -> ChatTurn:
    return ChatTurn(
        tenant_id=tenant,
        owner_id=owner,
        question=question,
        documents=sorted(map(str, documents)),
        response=serialize_answer(answer),
    )


def map_history(turn: ChatTurn) -> HistoryItem:
    # Historical records may contain a download_url. The API rebuilds it from IDs.
    return HistoryItem.model_validate(turn)
