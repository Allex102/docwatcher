from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request

from docwatcher.dependencies.auth import Bearer, access_claims
from docwatcher.documents.cleanup import DocumentCleanup
from docwatcher.documents.service import DocumentAccess
from docwatcher.documents.use_cases import DocumentUseCases
from docwatcher.exceptions.auth import Unauthorized
from docwatcher.infrastructure.unit_of_work import UnitOfWork


def get_document_access(
    request: Request,
    bearer: Bearer,
    x_tenant_id: Annotated[UUID | None, Header()] = None,
    x_user_id: Annotated[UUID | None, Header()] = None,
) -> DocumentAccess:
    state = request.app.state
    uow = UnitOfWork(state.session_factory)
    if "authorization" in request.headers:
        claims = access_claims(request, bearer)
        return DocumentAccess(uow, claims.tid, claims.sub, state.settings, session_id=claims.sid)
    if x_tenant_id is None or x_user_id is None:
        raise Unauthorized
    return DocumentAccess(uow, x_tenant_id, x_user_id, state.settings)


def get_document_service(
    request: Request, access: Annotated[DocumentAccess, Depends(get_document_access)]
) -> DocumentUseCases:
    state = request.app.state
    return DocumentUseCases(access, state.storage, DocumentCleanup(access.uow))
