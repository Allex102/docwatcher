from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from docwatcher.dependencies import get_rag_service
from docwatcher.observability import metrics, tracing
from docwatcher.rag.use_cases import RAGUseCases
from docwatcher.schemas import Answer, HistoryItem, Passage, Question, Search, rag_mappers

router = APIRouter(prefix="/api/v1", tags=["rag"], max_body_size=32768)

Service = Annotated[RAGUseCases, Depends(get_rag_service)]


@router.post("/search", summary="Поиск по доступным документам")
async def search(request: Search, service: Service, http: Request) -> list[Passage]:
    with tracing.operation(http, "search", request.mode, request.rerank):
        return [rag_mappers.passage(item) for item in await service.search(request)]


@router.post("/chat/completions", summary="Получить ответ с цитатами")
async def complete(request: Question, service: Service, http: Request) -> Answer:
    with tracing.operation(http, "chat", request.mode, request.rerank, request.agentic):
        answer = await service.answer(request)
        metrics.observe_answer(request, answer)
        return rag_mappers.answer(answer)


@router.get("/chat/history", summary="Посмотреть свои вопросы и ответы")
async def history(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[HistoryItem]:
    return [rag_mappers.history(item) for item in await service.history(limit, offset)]
