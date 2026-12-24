from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from docwatcher.dependencies import get_document_service
from docwatcher.documents.service import DocumentService
from docwatcher.rag.schemas import Answer, HistoryItem, Passage, Question, Search
from docwatcher.rag.service import RAGService

router = APIRouter(prefix="/api/v1", tags=["rag"], max_body_size=32768)


async def get_rag_service(
    request: Request,
    response: Response,
    docs: Annotated[DocumentService, Depends(get_document_service)],
) -> RAGService:
    response.headers["Cache-Control"] = "private, no-store"
    state = request.app.state
    return RAGService(docs, state.retriever, state.generator)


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
