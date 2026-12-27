from typing import Annotated
from uuid import UUID

from fastapi import Header, Request
from sqlalchemy import select

from docwatcher.auth.security import unauthorized
from docwatcher.dependencies.auth import Bearer, access_claims
from docwatcher.documents.service import DocumentService
from docwatcher.exceptions import Forbidden
from docwatcher.models import User


async def get_document_service(
    request: Request,
    bearer: Bearer,
    x_tenant_id: Annotated[UUID | None, Header()] = None,
    x_user_id: Annotated[UUID | None, Header()] = None,
) -> DocumentService:
    state = request.app.state
    if "authorization" in request.headers:
        claims = access_claims(request, bearer)
        return DocumentService(
            state.session_factory,
            state.storage,
            claims.tid,
            claims.sub,
            state.settings,
            session_id=claims.sid,
        )
    if x_tenant_id is None or x_user_id is None:
        raise unauthorized()
    if state.settings.app_env not in {"development", "testing"}:
        raise Forbidden
    # Legacy test fixtures have no usable password. Never impersonate a real account.
    async with state.session_factory.begin() as db:
        if await db.scalar(select(User.password_hash).where(User.id == x_user_id)) != "!":
            raise Forbidden
    return DocumentService(
        state.session_factory, state.storage, x_tenant_id, x_user_id, state.settings
    )
