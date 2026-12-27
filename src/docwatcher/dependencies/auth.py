from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from docwatcher.auth.access import active_session, membership
from docwatcher.auth.security import Claims, decode, signing_key, unauthorized
from docwatcher.config import Settings
from docwatcher.database import SessionDep
from docwatcher.exceptions import Forbidden
from docwatcher.models import AuthSession, Membership, User

Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


def auth_config(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    signing_key(settings)
    return settings


AuthConfig = Annotated[Settings, Depends(auth_config)]


def access_claims(request: Request, bearer: Bearer) -> Claims:
    if bearer is None or len(request.headers.getlist("authorization")) != 1:
        raise unauthorized()
    if "x-tenant-id" in request.headers or "x-user-id" in request.headers:
        raise Forbidden
    return decode(bearer.credentials, "access", request.app.state.settings)


@dataclass(frozen=True)
class Principal:
    member: Membership
    session: AuthSession
    user: User


async def current_user(
    db: SessionDep, claims: Annotated[Claims, Depends(access_claims)]
) -> Principal:
    member = await membership(db, claims.tid, claims.sub)
    session = await active_session(db, member, claims.sid)
    user = await db.get(User, claims.sub)
    if user is None:
        raise unauthorized()
    return Principal(member, session, user)


CurrentUser = Annotated[Principal, Depends(current_user)]


async def tenant_admin(current: CurrentUser) -> Membership:
    if current.member.role not in {"owner", "admin"}:
        raise Forbidden
    return current.member


Admin = Annotated[Membership, Depends(tenant_admin)]


async def platform_admin(current: CurrentUser) -> Principal:
    if not current.user.is_superadmin:
        raise Forbidden
    return current


Superadmin = Annotated[Principal, Depends(platform_admin)]
