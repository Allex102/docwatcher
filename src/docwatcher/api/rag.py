from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from docwatcher.dependencies import get_rag_service
from docwatcher.observability import metrics, tracing
from docwatcher.rag.service import RAGService
from docwatcher.schemas import Answer, HistoryItem, Passage, Question, Search

router = APIRouter(prefix="/api/v1", tags=["rag"], max_body_size=32768)

Service = Annotated[RAGService, Depends(get_rag_service)]


@router.post("/search", summary="Поиск по доступным документам")
async def search(request: Search, service: Service, http: Request) -> list[Passage]:
    with tracing.operation(http, "search", request.mode, request.rerank):
        return await service.search(request)


@router.post("/chat/completions", summary="Получить ответ с цитатами")
async def complete(request: Question, service: Service, http: Request) -> Answer:
    with tracing.operation(http, "chat", request.mode, request.rerank, request.agentic):
        answer = await service.answer(request)
        outcome = "conflict" if answer.has_conflict else "answered"
        if answer.insufficient_context:
            outcome = "refused"
        metrics.answers.labels(request.mode, str(request.agentic).lower(), outcome).inc()
        return answer


@router.get("/chat/history", summary="Посмотреть свои вопросы и ответы")
async def history(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[HistoryItem]:
    return await service.history(limit, offset)
