from typing import Annotated

from fastapi import APIRouter, Depends, Query

from docwatcher.dependencies import get_rag_service
from docwatcher.rag.service import RAGService
from docwatcher.schemas import Answer, HistoryItem, Passage, Question, Search

router = APIRouter(prefix="/api/v1", tags=["rag"], max_body_size=32768)

Service = Annotated[RAGService, Depends(get_rag_service)]


@router.post("/search", summary="Найти фрагменты в своих документах")
async def search(request: Search, service: Service) -> list[Passage]:
    return await service.search(request)


@router.post("/chat/completions", summary="Получить ответ с цитатами")
async def complete(request: Question, service: Service) -> Answer:
    return await service.answer(request)


@router.get("/chat/history", summary="Посмотреть свои вопросы и ответы")
async def history(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[HistoryItem]:
    return await service.history(limit, offset)
