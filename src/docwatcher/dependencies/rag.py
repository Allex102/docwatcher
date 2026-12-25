from typing import Annotated

from fastapi import Depends, Request, Response

from docwatcher.dependencies import get_document_service
from docwatcher.documents.service import DocumentService
from docwatcher.rag.service import RAGService


async def get_rag_service(
    request: Request,
    response: Response,
    docs: Annotated[DocumentService, Depends(get_document_service)],
) -> RAGService:
    response.headers["Cache-Control"] = "private, no-store"
    state = request.app.state
    return RAGService(docs, state.retriever, state.generator)
