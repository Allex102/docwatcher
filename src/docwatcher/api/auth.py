from uuid import UUID

from fastapi import APIRouter, Depends

from docwatcher.dependencies.auth import Account, Auth
from docwatcher.middleware.limits import limit_auth
from docwatcher.schemas.auth import (
    AcceptInvite,
    Login,
    Profile,
    Refresh,
    Register,
    SessionInfo,
    TokenPair,
)
from docwatcher.schemas.mappers import present, present_list

from .pagination import Limit, Offset

router = APIRouter(
    prefix="/api/v1/auth", tags=["auth"], dependencies=[Depends(limit_auth)], max_body_size=16384
)


@router.post("/register", status_code=201)
async def register(data: Register, cases: Auth) -> TokenPair:
    return present(TokenPair, await cases.register(data.tenant_name, data.email, data.password))


@router.post("/login", response_model=TokenPair)
async def login(data: Login, cases: Auth) -> TokenPair:
    return present(TokenPair, await cases.login(data.tenant_id, data.email, data.password))


@router.post("/accept-invite", status_code=201)
async def accept_invite(data: AcceptInvite, cases: Auth) -> TokenPair:
    return present(TokenPair, await cases.accept_invite(data.token, data.password))


@router.post("/refresh", response_model=TokenPair)
async def refresh(data: Refresh, cases: Auth) -> TokenPair:
    return present(TokenPair, await cases.refresh(data.refresh_token))


@router.get("/me")
async def me(cases: Account) -> Profile:
    return present(Profile, await cases.me())


@router.post("/logout", status_code=204)
async def logout(cases: Account) -> None:
    await cases.logout()


@router.get("/sessions", response_model=list[SessionInfo])
async def sessions(cases: Account, limit: Limit = 100, offset: Offset = 0) -> list[SessionInfo]:
    return present_list(SessionInfo, await cases.sessions(limit, offset))


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, cases: Account) -> None:
    await cases.revoke_session(session_id)
