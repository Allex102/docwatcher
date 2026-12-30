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

    def charge(policy: str) -> None:
        state.limits.check(policy, (docs.tenant, docs.owner))

    retrieval = RetrievalService(docs, state.retriever, state.reranker, charge=charge)
    return RAGUseCases(retrieval, state.generator, request_started=request.state.started_at)
