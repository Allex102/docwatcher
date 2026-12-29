from typing import Annotated

from fastapi import Depends, Request, Response

from docwatcher.documents.service import DocumentAccess
from docwatcher.rag.service import RetrievalService
from docwatcher.rag.use_cases import RAGUseCases

from .documents import get_document_access


async def get_rag_service(
    request: Request,
    response: Response,
    docs: Annotated[DocumentAccess, Depends(get_document_access)],
) -> RAGUseCases:
    response.headers["Cache-Control"] = "private, no-store"
    state = request.app.state
    retrieval = RetrievalService(docs, state.retriever, state.reranker)
    if request.method == "POST":
        # Only a verified session can spend a user's quota.
        await retrieval.check_access()
        policy = "search" if request.scope["route"].path == "/api/v1/search" else "chat"
        state.limits.check(policy, (docs.tenant, docs.owner))
    return RAGUseCases(retrieval, state.generator)
