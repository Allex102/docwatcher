from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from docwatcher.auth.access import Authorized
from docwatcher.auth.security import Claims, decode, signing_key
from docwatcher.auth.use_cases import AccountUseCases, AuthUseCases
from docwatcher.exceptions import Forbidden
from docwatcher.exceptions.auth import Unauthorized
from docwatcher.infrastructure.unit_of_work import UnitOfWork

Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def access_claims(request: Request, bearer: Bearer) -> Claims:
    if bearer is None or len(request.headers.getlist("authorization")) != 1:
        raise Unauthorized
    if "x-tenant-id" in request.headers or "x-user-id" in request.headers:
        raise Forbidden
    return decode(bearer.credentials, "access", request.app.state.settings)


def auth(request: Request) -> AuthUseCases:
    state = request.app.state
    signing_key(state.settings)
    return AuthUseCases(UnitOfWork(state.session_factory), state.settings)


def authorized(request: Request, claims: Annotated[Claims, Depends(access_claims)]) -> Authorized:
    return Authorized(UnitOfWork(request.app.state.session_factory), claims)


Access = Annotated[Authorized, Depends(authorized)]


def account(access: Access) -> AccountUseCases:
    return AccountUseCases(access)


Auth = Annotated[AuthUseCases, Depends(auth)]
Account = Annotated[AccountUseCases, Depends(account)]
