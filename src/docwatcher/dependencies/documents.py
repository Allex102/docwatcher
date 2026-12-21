from typing import Annotated
from uuid import UUID

from fastapi import Header, Request

from docwatcher.documents.service import DocumentService
from docwatcher.exceptions import Forbidden


async def get_document_service(
    request: Request, x_tenant_id: Annotated[UUID, Header()], x_user_id: Annotated[UUID, Header()]
) -> DocumentService:
    state = request.app.state
    if state.settings.app_env not in {"development", "testing"}:
        raise Forbidden
    return DocumentService(
        state.session_factory, state.storage, x_tenant_id, x_user_id, state.settings
    )
