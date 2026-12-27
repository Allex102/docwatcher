"""Authenticated API with independent transactions visible to Compose workers."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import delete, select

from docwatcher.config import Settings
from docwatcher.main import create_app
from docwatcher.models import AuditEvent, AuthSession, Invitation, Membership, Tenant, User
from docwatcher.schemas.auth import TokenPair

PASSWORD = "a local test password"


def headers(pair: TokenPair) -> dict[str, str]:
    return {"Authorization": f"Bearer {pair.access_token}"}


async def register(api: httpx.AsyncClient, email: str) -> TokenPair:
    result = await api.post(
        "auth/register", json={"tenant_name": "Company", "email": email, "password": PASSWORD}
    )
    assert result.status_code == 201, result.text
    assert result.headers["cache-control"] == "private, no-store"
    return TokenPair.model_validate(result.json())


async def invite(api: httpx.AsyncClient, actor: TokenPair, email: str, role: str) -> str:
    result = await api.post(
        "admin/invitations", headers=headers(actor), json={"email": email, "role": role}
    )
    assert result.status_code == 201, result.text
    return str(result.json()["token"])


async def accept(api: httpx.AsyncClient, token: str) -> TokenPair:
    result = await api.post("auth/accept-invite", json={"token": token, "password": PASSWORD})
    assert result.status_code == 201, result.text
    return TokenPair.model_validate(result.json())


@asynccontextmanager
async def authenticated_api(
    config: Settings,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncExitStack, TokenPair]]:
    assert config.app_env == "testing"
    app = create_app(config.model_copy(update={"jwt_secret_key": SecretStr(uuid4().hex)}))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
        ) as api,
        AsyncExitStack() as cleanup,
    ):
        owner = await register(api, f"{uuid4()}@example.org")
        api.headers.update(headers(owner))
        tenant = owner.tenant_id

        async def remove_account() -> None:
            async with app.state.session_factory.begin() as db:
                for model in (AuditEvent, AuthSession, Invitation):
                    await db.execute(delete(model).where(model.tenant_id == tenant))
                users = list(
                    await db.scalars(
                        delete(Membership)
                        .where(Membership.tenant_id == tenant)
                        .returning(Membership.user_id)
                    )
                )
                await db.execute(
                    delete(User).where(
                        User.id.in_(users),
                        ~select(Membership.user_id).where(Membership.user_id == User.id).exists(),
                    )
                )
                await db.execute(delete(Tenant).where(Tenant.id == tenant))

        cleanup.push_async_callback(remove_account)
        yield api, cleanup, owner
