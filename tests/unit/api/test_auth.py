from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from docwatcher.auth.access import can_manage
from docwatcher.auth.security import decode, issue_tokens
from docwatcher.config import Settings
from docwatcher.exceptions.auth import Unauthorized
from docwatcher.main import create_app
from docwatcher.models import AuthSession


def test_token_scope_and_expiry() -> None:
    settings = Settings(_env_file="env.example", jwt_secret_key=SecretStr(uuid4().hex))
    session = AuthSession(
        id=uuid4(),
        tenant_id=uuid4(),
        user_id=uuid4(),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    pair = issue_tokens(session, settings)
    claims = decode(pair.access_token, "access", settings)
    assert (claims.sub, claims.tid, claims.sid) == (session.user_id, session.tenant_id, session.id)
    assert pair.expires_in <= settings.jwt_access_token_expire_minutes * 60
    different_key = settings.model_copy(update={"jwt_secret_key": SecretStr(uuid4().hex)})
    session.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    expired = issue_tokens(session, settings)
    for token, config in [
        (expired.access_token, settings),
        (pair.refresh_token, settings),
        (pair.access_token, different_key),
        ("malformed", settings),
        ("x" * 2049, settings),
    ]:
        with pytest.raises(Unauthorized) as error:
            decode(token, "access", config)
        assert error.value.status_code == 401


def test_reject_short_key() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file="env.example", jwt_secret_key=SecretStr("short-secret"))
    assert "short-secret" not in str(error.value)


@pytest.mark.parametrize("role", ["owner", "admin", "editor", "viewer", "unknown"])
def test_admin_boundaries(role: str) -> None:
    assert not can_manage(role, "owner")
    assert not can_manage(role, "superadmin")
    assert can_manage(role, "admin") == (role == "owner")
    for target in ["viewer", "editor"]:
        assert can_manage(role, target) == (role in {"admin", "owner"})


async def test_production_no_key() -> None:
    config = Settings(_env_file="env.example", jwt_secret_key=None, app_env="production")
    app = create_app(config)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
        ) as api,
    ):
        result = await api.get("documents")
        assert result.status_code == 401 and result.headers["www-authenticate"] == "Bearer"
        result = await api.post(
            "auth/register",
            json={"tenant_name": "Demo", "email": "a@example.org", "password": "never-echo-this"},
        )
        assert result.status_code == 503
        assert "never-echo-this" not in result.text


async def test_public_registration_cannot_grant_privileges() -> None:
    settings = Settings(_env_file="env.example", jwt_secret_key=SecretStr(uuid4().hex))
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
        ) as api,
    ):
        data = {"tenant_name": "Demo", "email": "a@example.org", "password": "never-echo-this"}
        invalid: list[dict[str, object]] = [
            {"tenant_id": str(uuid4())},
            {"role": "owner"},
            {"is_superadmin": True},
            {"password": "short"},
        ]
        for extra in invalid:
            result = await api.post("auth/register", json=data | extra)
            assert result.status_code == 422
            assert "never-echo-this" not in result.text
        assert (
            await api.get("admin/members", headers={"Authorization": "Basic invalid"})
        ).status_code == 401
