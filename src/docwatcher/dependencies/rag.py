from typing import Annotated

from fastapi import Depends, Request, Response

from docwatcher.documents.service import DocumentService
from docwatcher.rag.service import RAGService

from .documents import get_document_service


async def get_rag_service(
    request: Request,
    response: Response,
    docs: Annotated[DocumentService, Depends(get_document_service)],
) -> RAGService:
    response.headers["Cache-Control"] = "private, no-store"
    state = request.app.state
    if request.method == "POST":
        async with docs.transaction():
            # Only a verified session can spend a user's quota.
            policy = "search" if request.scope["route"].path == "/api/v1/search" else "chat"
            state.limits.check(policy, (docs.tenant, docs.owner))
    return RAGService(docs, state.retriever, state.generator, state.reranker)
