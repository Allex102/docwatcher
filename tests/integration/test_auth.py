"""HTTP authentication and tenant isolation with a real PostgreSQL transaction."""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from docwatcher.administration.repository import TenantRepository
from docwatcher.auth.repository import prune_expired
from docwatcher.auth.security import hash_password, verify_password
from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.main import create_app
from docwatcher.models import AuditEvent, AuthSession, Document, Invitation, Tenant, User
from docwatcher.schemas.auth import TokenPair
from tests.support.jwt_api import PASSWORD, accept, authenticated_api, headers, invite, register

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Needs PostgreSQL"),
]

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def client_db(
    request: pytest.FixtureRequest,
) -> AsyncIterator[tuple[httpx.AsyncClient, Factory]]:
    settings = Settings(_env_file="env.example", jwt_secret_key=SecretStr(uuid4().hex))
    assert settings.app_env == "testing"
    if getattr(request, "param", None) == "production":
        settings = settings.model_copy(update={"app_env": "production"})
    if getattr(request, "param", None) == "throttled":
        settings = settings.model_copy(
            update={"chat_requests_per_minute": 1, "search_requests_per_minute": 1}
        )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        app.state.engine.connect() as conn,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
        ) as api,
    ):
        await conn.begin()
        factory = async_sessionmaker(
            conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        app.state.session_factory = factory
        yield api, factory


@pytest.mark.parametrize(
    "endpoint", ["documents", "chat/history", "admin/members", "auth/sessions"]
)
async def test_pagination_boundaries(
    client_db: tuple[httpx.AsyncClient, Factory], endpoint: str
) -> None:
    api, _ = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    for offset in (-1, 2**63):
        response = await api.get(endpoint, headers=headers(owner), params={"offset": offset})
        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
    last = await api.get(endpoint, headers=headers(owner), params={"offset": 2**63 - 1})
    assert last.raise_for_status().json() == []


async def test_active_sessions_paginate_ties(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    auth = headers(owner)
    path = "auth/sessions"
    (original,) = (await api.get(path, headers=auth)).raise_for_status().json()
    now = datetime.now(UTC)
    ids = sorted(uuid4() for _ in range(100))
    async with factory.begin() as db:
        for sid in ids:
            db.add(
                AuthSession(
                    id=sid,
                    tenant_id=owner.tenant_id,
                    user_id=owner.user_id,
                    refresh_digest=uuid4().hex,
                    created_at=now - timedelta(hours=1),
                    expires_at=now + timedelta(days=1),
                )
            )
    first = (await api.get(path, headers=auth)).raise_for_status().json()
    last = (await api.get(path + "?offset=100", headers=auth)).raise_for_status().json()
    assert len(first) == 100 and len(last) == 1
    assert first[0] == original
    assert [UUID(row["id"]) for row in first[1:] + last] == ids
    page = await api.get(path + "?offset=99&limit=1", headers=auth)
    assert page.raise_for_status().json() == first[-1:]
    assert (await api.get(path + "?limit=101", headers=auth)).status_code == 422


async def test_rotation_and_revocation(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    email = f"{uuid4()}@example.org"
    owner = await register(api, email.upper())
    credentials = {"tenant_id": str(owner.tenant_id), "email": email, "password": PASSWORD}
    async with factory() as db:
        user = await db.get(User, owner.user_id)
        assert user and user.email == email and user.password_hash.startswith("$argon2id$")
        assert owner.refresh_token != await db.scalar(
            select(AuthSession.refresh_digest).where(AuthSession.user_id == owner.user_id)
        )
    assert (await api.get("auth/me", headers=headers(owner))).json()["role"] == "owner"
    assert (await api.get("documents", headers=headers(owner))).json() == []
    dev = {"X-Tenant-ID": str(owner.tenant_id), "X-User-ID": str(owner.user_id)}
    for extra in [dev, headers(owner) | dev]:
        assert (await api.get("documents", headers=extra)).status_code == 403
    assert (
        await api.get("documents", headers={"Authorization": f"Bearer {owner.refresh_token}"})
    ).status_code == 401
    assert (
        await api.post("auth/refresh", json={"refresh_token": owner.access_token})
    ).status_code == 401
    invalid = await api.post("auth/login", json=credentials | {"password": PASSWORD + "!"})
    assert invalid.status_code == 401
    assert invalid.headers["WWW-Authenticate"] == "Bearer"
    assert invalid.json()["code"] == "http_error"
    events = (await api.get("admin/audit", headers=headers(owner))).json()
    failed = next(e for e in events if e["action"] == "login.failed")
    assert failed["actor_id"] is None and failed["target_id"] == str(owner.user_id)
    assert email not in str(failed) and PASSWORD not in str(failed)
    another = TokenPair.model_validate((await api.post("auth/login", json=credentials)).json())
    sessions = (await api.get("auth/sessions", headers=headers(owner))).raise_for_status().json()
    assert len(sessions) == 2
    assert all(set(session) == {"id", "created_at", "expires_at"} for session in sessions)

    original = {"refresh_token": owner.refresh_token}
    rotated = TokenPair.model_validate((await api.post("auth/refresh", json=original)).json())
    assert rotated.refresh_token != owner.refresh_token
    assert (await api.get("chat/history", headers=headers(rotated))).json() == []
    replay = await api.post("auth/refresh", json=original)
    assert replay.status_code == 401
    assert replay.headers["WWW-Authenticate"] == "Bearer"
    assert replay.json()["code"] == "invalid_refresh"
    audit = (await api.get("admin/audit", headers=headers(another))).raise_for_status().json()
    assert sum(e["action"] == "session.replay" for e in audit) == 1
    assert (
        await api.post("auth/refresh", json={"refresh_token": rotated.refresh_token})
    ).status_code == 401
    for path in ["auth/me", "chat/history", "documents", "admin/members"]:
        assert (await api.get(path, headers=headers(rotated))).status_code == 401
    assert (await api.post("auth/logout", headers=headers(another))).status_code == 204
    assert (await api.get("auth/me", headers=headers(another))).status_code == 401


@pytest.mark.parametrize("operation", ["login", "accept-invite"])
async def test_password_change_during_verification(
    client_db: tuple[httpx.AsyncClient, Factory], monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    api, factory = client_db
    email = f"{uuid4()}@example.org"
    account = await register(api, email)
    if operation == "login":
        payload = {"tenant_id": str(account.tenant_id), "email": email}
    else:
        owner = await register(api, f"{uuid4()}@example.org")
        payload = {"token": await invite(api, owner, email, "viewer")}

    async def verify_and_change(password: SecretStr, stored: str | None) -> bool:
        # The fixture wraps each application transaction in a savepoint.
        assert not factory.kw["bind"].in_nested_transaction()
        assert await verify_password(password, stored)
        async with factory.begin() as db:
            await db.execute(
                update(User).where(User.id == account.user_id).values(password_hash="!")
            )
        return True

    monkeypatch.setattr("docwatcher.auth.use_cases.verify_password", verify_and_change)
    response = await api.post(f"auth/{operation}", json=payload | {"password": PASSWORD})
    assert response.status_code == 401
    async with factory() as db:
        sessions = await db.scalars(
            select(AuthSession).where(AuthSession.user_id == account.user_id)
        )
        assert len(sessions.all()) == 1
        if operation == "accept-invite":
            assert await db.scalar(select(Invitation).where(Invitation.email == email))


async def test_invite_expires_during_password_hashing(
    client_db: tuple[httpx.AsyncClient, Factory], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    email = f"{uuid4()}@example.org"
    token = await invite(api, owner, email, "viewer")

    async def hash_and_expire(password: SecretStr) -> str:
        assert not factory.kw["bind"].in_nested_transaction()
        async with factory.begin() as db:
            await db.execute(
                update(Invitation)
                .where(Invitation.email == email)
                .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
            )
        return await hash_password(password)

    monkeypatch.setattr("docwatcher.auth.use_cases.hash_password", hash_and_expire)
    response = await api.post("auth/accept-invite", json={"token": token, "password": PASSWORD})
    assert response.status_code == 403
    async with factory() as db:
        assert await db.scalar(select(User).where(User.email == email)) is None


async def test_tenant_admin(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    email = f"{uuid4()}@example.org"
    other = await register(api, email)
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    admin_headers = headers(admin)
    assert (await api.get("admin/tenants", headers=admin_headers)).status_code == 403
    assert (
        await api.post(
            "admin/invitations", headers=admin_headers, json={"role": "admin", "email": email}
        )
    ).status_code == 403
    token = await invite(api, admin, email, "viewer")
    async with factory() as db:
        assert token != await db.scalar(
            select(Invitation.digest).where(Invitation.issuer_id == admin.user_id)
        )
    assert (
        await api.post("auth/accept-invite", json={"token": token, "password": PASSWORD + "!"})
    ).status_code == 401
    viewer = await accept(api, token)
    assert viewer.user_id == other.user_id and viewer.tenant_id == owner.tenant_id
    assert (
        await api.post("auth/accept-invite", json={"token": token, "password": PASSWORD})
    ).status_code == 403
    assert (await api.get("admin/members", headers=headers(viewer))).status_code == 403
    assert len((await api.get("admin/members", headers=admin_headers)).json()) == 3
    assert (
        await api.post("search", headers=headers(viewer), json={"query": "q", "mode": "keyword"})
    ).json() == []
    assert (
        await api.post("documents", headers=headers(viewer), files={"file": ("a.txt", b"data")})
    ).status_code == 403
    target = f"admin/members/{viewer.user_id}"
    for uid in [owner.user_id, admin.user_id]:
        assert (
            await api.patch(f"admin/members/{uid}", headers=admin_headers, json={"blocked": True})
        ).status_code == 403
    assert (
        await api.patch(target, headers=admin_headers, json={"role": "admin"})
    ).status_code == 403
    assert (
        await api.patch(
            f"admin/members/{admin.user_id}", headers=headers(other), json={"blocked": True}
        )
    ).status_code == 404

    credentials = {"tenant_id": str(owner.tenant_id), "email": email, "password": PASSWORD}
    assert (
        await api.patch(target, headers=admin_headers, json={"blocked": True})
    ).status_code == 204
    assert (await api.get("auth/me", headers=headers(viewer))).status_code == 403
    assert (await api.post("auth/login", json=credentials)).status_code == 403
    assert (await api.get("auth/me", headers=headers(other))).status_code == 200
    assert (
        await api.patch(target, headers=admin_headers, json={"blocked": False, "role": "editor"})
    ).status_code == 204
    assert (await api.get("auth/me", headers=headers(viewer))).status_code == 401
    editor = TokenPair.model_validate((await api.post("auth/login", json=credentials)).json())
    assert (await api.get("auth/me", headers=headers(editor))).json()["role"] == "editor"
    assert (await api.delete(target + "/sessions", headers=admin_headers)).status_code == 204
    assert (await api.get("auth/me", headers=headers(editor))).status_code == 401
    audit = await api.get("admin/audit", headers=admin_headers)
    assert {
        "member.blocked",
        "member.unblocked",
        "member.role.editor",
        "member.sessions_revoked",
    } <= {event["action"] for event in audit.json()}
    assert (
        token not in audit.text
        and PASSWORD not in audit.text
        and admin.access_token not in audit.text
    )

    pending = await invite(api, admin, f"{uuid4()}@example.org", "editor")
    assert (
        await api.patch(
            f"admin/members/{admin.user_id}", headers=headers(owner), json={"role": "viewer"}
        )
    ).status_code == 204
    assert (
        await api.post("auth/accept-invite", json={"token": pending, "password": PASSWORD})
    ).status_code == 403
    assert (await api.get("admin/members", headers=admin_headers)).status_code == 401


async def test_admin_metadata_only(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    other = await register(api, f"{uuid4()}@example.org")
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    async with factory.begin() as db:
        for actor in (owner, other):
            db.add(Document(tenant_id=actor.tenant_id, owner_id=actor.user_id, title="Private"))
        await db.execute(update(User).where(User.id == admin.user_id).values(is_superadmin=True))
    auth = headers(admin)
    assert (await api.get("admin/tenants", headers=auth)).status_code == 200
    metadata = (await api.get("admin/documents", headers=auth)).json()
    assert len(metadata) == 1 and UUID(metadata[0]["owner_id"]) == owner.user_id
    assert (await api.get("documents", headers=auth)).json() == []
    assert (await api.get("documents/" + metadata[0]["id"], headers=auth)).status_code == 404
    assert (await api.get("chat/history", headers=auth)).json() == []


async def test_cancel_invite_and_revoke_own_session(
    client_db: tuple[httpx.AsyncClient, Factory],
) -> None:
    api, _ = client_db
    email = f"{uuid4()}@example.org"
    owner = await register(api, email)
    auth = headers(owner)
    profile = (await api.get("auth/me", headers=auth)).json()
    token = await invite(api, owner, f"{uuid4()}@example.org", "editor")
    pending = await api.get("admin/invitations", headers=auth)
    assert token not in pending.text and "digest" not in pending.text
    (invitation,) = pending.json()
    assert (
        await api.delete("admin/invitations/" + invitation["id"], headers=auth)
    ).status_code == 204
    assert (
        await api.post("auth/accept-invite", json={"token": token, "password": PASSWORD})
    ).status_code == 403
    second = await api.post(
        "auth/login", json={"email": email, "password": PASSWORD, "tenant_id": str(owner.tenant_id)}
    )
    second_auth = headers(TokenPair.model_validate(second.json()))
    assert (
        await api.delete("auth/sessions/" + profile["session_id"], headers=second_auth)
    ).status_code == 204
    assert (await api.get("auth/me", headers=auth)).status_code == 401
    assert (await api.get("auth/me", headers=second_auth)).status_code == 200


@pytest.mark.parametrize("client_db", ["production"], indirect=True)
async def test_production_bearer(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, _ = client_db
    email = f"{uuid4()}@example.org"
    owner = await register(api, email)
    login = await api.post(
        "auth/login", json={"email": email, "password": PASSWORD, "tenant_id": str(owner.tenant_id)}
    )
    auth = headers(TokenPair.model_validate(login.json()))
    for route in ["auth/me", "admin/members", "documents", "chat/history"]:
        assert (await api.get(route, headers=auth)).status_code == 200
        assert (await api.get(route)).status_code == 401
    legacy = {"X-Tenant-ID": str(owner.tenant_id), "X-User-ID": str(owner.user_id)}
    assert (await api.get("documents", headers=legacy)).status_code == 403
    assert (await api.get("documents", headers=auth | legacy)).status_code == 403


async def test_groups_and_grants(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    other = await register(api, f"{uuid4()}@example.org")
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    editor = await accept(api, await invite(api, admin, f"{uuid4()}@example.org", "editor"))
    auth, manager, reader = headers(owner), headers(admin), headers(editor)
    doc_id = uuid4()
    async with factory.begin() as db:
        db.add(
            Document(
                id=doc_id, tenant_id=owner.tenant_id, owner_id=owner.user_id, title="policy.txt"
            )
        )
    path = f"documents/{doc_id}"
    groups = "admin/groups"
    assert (await api.post(groups, headers=reader, json={"name": "HR"})).status_code == 403
    response = await api.post(groups, headers=manager, json={"name": " HR "})
    assert response.status_code == 201, response.text
    group = response.json()["id"]
    members = f"{groups}/{group}/members"
    assert (await api.post(groups, headers=auth, json={"name": "HR"})).status_code == 409
    assert (await api.get(groups, headers=auth)).json()[0]["name"] == "HR"
    foreign = (await api.post(groups, headers=headers(other), json={"name": "HR"})).json()["id"]
    assert (await api.get(members, headers=headers(other))).status_code == 404
    assert (await api.put(f"{members}/{other.user_id}", headers=auth)).status_code == 404
    for uid in (admin.user_id, owner.user_id):
        assert (await api.put(f"{members}/{uid}", headers=manager)).status_code == 403
    assert (await api.put(f"{path}/acl/group/{foreign}", headers=auth)).status_code == 404
    assert (await api.put(f"{path}/acl/user/{other.user_id}", headers=auth)).status_code == 404
    group_grant = f"{path}/acl/group/{group}"
    direct = f"{path}/acl/user/{editor.user_id}"
    assert (await api.put(group_grant, headers=manager)).status_code == 404
    assert (await api.put(group_grant, headers=auth)).status_code == 204
    assert (await api.get(path, headers=reader)).status_code == 404
    member = f"{members}/{editor.user_id}"
    for _ in range(2):
        assert (await api.put(member, headers=manager)).status_code == 204
    assert len((await api.get(members, headers=auth)).json()) == 1
    assert (await api.get(path, headers=reader)).json()["owner_id"] == str(owner.user_id)
    # Editors can mutate their own documents only, even when they have read access.
    assert (await api.get(path + "/acl", headers=reader)).status_code == 404
    assert (await api.delete(group_grant, headers=reader)).status_code == 404
    assert (await api.delete(path, headers=reader)).status_code == 404
    for suffix in ["/reindex", "/versions/1/reprocess"]:
        assert (await api.post(path + suffix, headers=reader)).status_code == 404
    assert (
        await api.post(path + "/versions", headers=reader, files={"file": ("a.txt", b"x")})
    ).status_code == 404
    for _ in range(2):
        assert (await api.put(direct, headers=auth)).status_code == 204
    grants = (await api.get(path + "/acl", headers=auth)).json()
    assert len(grants) == 2 and {g["kind"] for g in grants} == {"user", "group"}
    assert len((await api.get("documents", headers=reader)).json()) == 1
    assert (await api.delete(member, headers=manager)).status_code == 204
    assert (await api.get(path, headers=reader)).status_code == 200
    assert (await api.delete(direct, headers=auth)).status_code == 204
    assert (await api.get(path, headers=reader)).status_code == 404
    assert (await api.put(member, headers=manager)).status_code == 204
    assert (await api.delete(f"{groups}/{group}", headers=manager)).status_code == 403
    assert (await api.delete(f"{groups}/{group}", headers=auth)).status_code == 204
    assert (await api.get(path + "/acl", headers=auth)).json() == []
    assert (await api.get("documents", headers=reader)).json() == []
    events = (await api.get("admin/audit?limit=100", headers=auth)).json()
    (grant,) = [e for e in events if e["action"] == "document.granted.user"]
    assert grant["target_id"] == str(editor.user_id) and grant["resource_id"] == str(doc_id)


@pytest.mark.parametrize("cross_tenant", [False, True], ids=["self", "opposite-directions"])
async def test_concurrent_tenant_renames(
    monkeypatch: pytest.MonkeyPatch, cross_tenant: bool
) -> None:
    settings = Settings()
    # Separate connections allow PostgreSQL to actually contend for the two rows.
    async with (
        authenticated_api(settings) as (first, _, a),
        authenticated_api(settings) as (second, _, b),
    ):
        engine = create_async_engine(database_url(settings.db))
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    update(User)
                    .where(User.id.in_([a.user_id, b.user_id]))
                    .values(is_superadmin=True)
                )
            barrier = asyncio.Barrier(2)
            lock = TenantRepository.lock_for_change

            async def together(
                repo: TenantRepository, home: UUID, target: UUID, operator: UUID
            ) -> Tenant | None:
                await barrier.wait()
                return await lock(repo, home, target, operator)

            monkeypatch.setattr(TenantRepository, "lock_for_change", together)
            other = b.tenant_id if cross_tenant else a.tenant_id
            async with asyncio.timeout(10):
                responses = await asyncio.gather(
                    first.patch(f"admin/tenants/{other}", json={"name": "First"}),
                    (second if cross_tenant else first).patch(
                        f"admin/tenants/{a.tenant_id}", json={"name": "Second"}
                    ),
                )
            assert [r.raise_for_status().json()["name"] for r in responses] == ["First", "Second"]
            async with engine.connect() as conn:
                rows = await conn.execute(
                    select(Tenant.id, Tenant.name).where(Tenant.id.in_([a.tenant_id, b.tenant_id]))
                )
                names = dict(rows.tuples().all())
            if cross_tenant:
                assert names == {a.tenant_id: "Second", b.tenant_id: "First"}
            else:
                assert names[a.tenant_id] in {"First", "Second"}
                assert names[b.tenant_id] == "Company"
        finally:
            # Cross-tenant audit rows reference the other fixture's user. Remove
            # these test events before either fixture deletes its account.
            if cross_tenant:
                async with engine.begin() as conn:
                    await conn.execute(
                        delete(AuditEvent).where(
                            AuditEvent.tenant_id.in_([a.tenant_id, b.tenant_id]),
                            AuditEvent.actor_id.in_([a.user_id, b.user_id]),
                            AuditEvent.action == "tenant.renamed",
                        )
                    )
            await engine.dispose()


async def test_platform_suspension(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    operator = await register(api, f"{uuid4()}@example.org")
    email = f"{uuid4()}@example.org"
    owner = await register(api, email)
    tenant = f"admin/tenants/{owner.tenant_id}"
    credentials = {"email": email, "password": PASSWORD, "tenant_id": str(owner.tenant_id)}
    auth, company = headers(operator), headers(owner)
    pending = await invite(api, owner, f"{uuid4()}@example.org", "editor")
    suspend = {"suspended": True}
    assert (await api.patch(tenant, headers=auth, json=suspend)).status_code == 403
    async with factory.begin() as db:
        await db.execute(update(User).where(User.id == operator.user_id).values(is_superadmin=True))
    assert (
        await api.patch(f"admin/tenants/{operator.tenant_id}", headers=auth, json=suspend)
    ).status_code == 403
    assert (await api.patch(tenant, headers=auth, json={"suspended": "false"})).status_code == 422
    response = await api.patch(tenant, headers=auth, json=suspend | {"name": "Renamed"})
    assert response.raise_for_status().json()["suspended"] is True
    assert response.json()["name"] == "Renamed"
    for path in ["auth/me", "admin/members", "documents", "chat/history"]:
        assert (await api.get(path, headers=company)).status_code == 403
    assert (
        await api.post("search", headers=company, json={"mode": "keyword", "query": "q"})
    ).status_code == 403
    assert (await api.post("auth/login", json=credentials)).status_code == 403
    assert (await api.get("auth/me", headers=auth)).status_code == 200
    assert (await api.patch(tenant, headers=auth, json={"suspended": False})).status_code == 200
    assert (await api.get("auth/me", headers=company)).status_code == 401
    assert (
        await api.post("auth/refresh", json={"refresh_token": owner.refresh_token})
    ).status_code == 401
    assert (
        await api.post("auth/accept-invite", json={"token": pending, "password": PASSWORD})
    ).status_code == 403
    login = await api.post("auth/login", json=credentials)
    restored = TokenPair.model_validate(login.raise_for_status().json())
    events = (await api.get("admin/audit", headers=headers(restored))).json()
    assert {"tenant.suspended", "tenant.resumed", "tenant.renamed"} <= {e["action"] for e in events}


@pytest.mark.parametrize("client_db", ["throttled"], indirect=True)
async def test_user_quotas(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, _ = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    address = f"{uuid4()}@example.org"
    other_tenant = await register(api, address)
    viewer = await accept(api, await invite(api, owner, address, "viewer"))
    query = {"query": "тест", "mode": "keyword"}
    chat = {"question": "тест", "mode": "keyword"}
    user = headers(viewer)
    assert (await api.post("search", headers=user, json=query)).status_code == 200
    assert (await api.post("chat/completions", headers=user, json=chat)).status_code == 200
    fresh = await api.post(
        "auth/login",
        json={"tenant_id": str(owner.tenant_id), "email": address, "password": PASSWORD},
    )
    new_session = headers(TokenPair.model_validate(fresh.raise_for_status().json()))
    agent = await api.post("chat/completions", headers=new_session, json=chat | {"agentic": True})
    assert agent.status_code == 429
    for path, body in (("chat/completions", chat), ("search", query)):
        blocked = await api.post(path, headers=new_session, json=body)
        assert blocked.status_code == 429 and 0 < int(blocked.headers["retry-after"]) <= 60
        for distinct in (owner, other_tenant):
            assert (await api.post(path, headers=headers(distinct), json=body)).status_code == 200
    assert (await api.get("chat/history", headers=user)).status_code == 200


async def test_simultaneous_refresh() -> None:
    # Each request gets an independent DB connection, unlike the savepoint fixture.
    async with authenticated_api(Settings()) as (api, _, owner):
        data = {"refresh_token": owner.refresh_token}
        async with asyncio.timeout(15):
            responses = await asyncio.gather(
                api.post("auth/refresh", json=data), api.post("auth/refresh", json=data)
            )
        success, replay = sorted(responses, key=lambda r: r.status_code)
        assert success.status_code == 200 and replay.status_code == 401
        assert replay.json()["code"] == "invalid_refresh"
        pair = TokenPair.model_validate(success.json())
        assert (await api.get("auth/me", headers=headers(pair))).status_code == 401
        assert (
            await api.post("auth/refresh", json={"refresh_token": pair.refresh_token})
        ).status_code == 401


async def test_expired_credentials(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    await invite(api, owner, f"{uuid4()}@example.org", "editor")
    past = datetime(2000, 1, 1, tzinfo=UTC)
    async with factory.begin() as db:
        await db.execute(
            update(AuthSession)
            .where(AuthSession.tenant_id == owner.tenant_id)
            .values(expires_at=past)
        )
        await db.execute(
            update(Invitation)
            .where(Invitation.tenant_id == owner.tenant_id)
            .values(expires_at=past)
        )
    active = await register(api, f"{uuid4()}@example.org")
    await invite(api, active, f"{uuid4()}@example.org", "viewer")
    async with factory.begin() as db:
        assert await prune_expired(db, limit=1) == 2
        for model in (AuthSession, Invitation):
            assert (
                await db.scalar(select(model.id).where(model.tenant_id == owner.tenant_id)) is None
            )
            assert await db.scalar(select(model.id).where(model.tenant_id == active.tenant_id))
    assert (await api.get("auth/me", headers=headers(owner))).status_code == 401
    assert (await api.get("auth/me", headers=headers(active))).status_code == 200


async def test_transfer_blocked_owner(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    admin = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "admin"))
    editor = await accept(api, await invite(api, admin, f"{uuid4()}@example.org", "editor"))
    next_editor = await accept(api, await invite(api, admin, f"{uuid4()}@example.org", "editor"))
    viewer = await accept(api, await invite(api, admin, f"{uuid4()}@example.org", "viewer"))
    outsider = await register(api, f"{uuid4()}@example.org")
    doc_id = uuid4()
    async with factory.begin() as db:
        db.add(
            Document(
                id=doc_id,
                tenant_id=owner.tenant_id,
                owner_id=editor.user_id,
                title="report.txt",
                organization_read=True,
            )
        )
    doc = f"documents/{doc_id}"
    url = f"admin/{doc}/transfer"
    data = {"previous_owner_id": str(editor.user_id), "owner_id": str(next_editor.user_id)}
    manager = headers(admin)
    (await api.put(f"{doc}/acl/user/{viewer.user_id}", headers=headers(editor))).raise_for_status()
    assert (await api.post(url, json=data, headers=manager)).status_code == 409
    (
        await api.patch(f"admin/members/{editor.user_id}", headers=manager, json={"blocked": True})
    ).raise_for_status()
    assert (await api.post(url, json=data, headers=headers(next_editor))).status_code == 403
    for target, expected in ((admin, 403), (owner, 403), (viewer, 403), (outsider, 404)):
        response = await api.post(
            url, json=data | {"owner_id": str(target.user_id)}, headers=manager
        )
        assert response.status_code == expected
    assert (await api.post(url, json=data, headers=manager)).status_code == 204
    assert (await api.post(url, json=data, headers=manager)).status_code == 409
    assert (await api.get(doc, headers=headers(next_editor))).json()["owner_id"] == str(
        next_editor.user_id
    )
    assert (await api.get(doc, headers=headers(viewer))).status_code == 404
    assert (await api.get(doc, headers=manager)).status_code == 404
    events = (await api.get("admin/audit?limit=100", headers=manager)).json()
    assert {(e["action"], e["target_id"]) for e in events if e["resource_id"] == str(doc_id)} >= {
        ("document.transferred_from", str(editor.user_id)),
        ("document.transferred_to", str(next_editor.user_id)),
    }


async def test_bulk_sharing(client_db: tuple[httpx.AsyncClient, Factory]) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    outsider = await register(api, f"{uuid4()}@example.org")
    email = f"{uuid4()}@example.org"
    viewer = await accept(api, await invite(api, owner, email, "viewer"))
    editor = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "editor"))
    auth, guest, author = headers(owner), headers(viewer), headers(editor)
    ids = [uuid4(), uuid4(), uuid4()]
    async with factory.begin() as db:
        for i, uid in enumerate(ids):
            db.add(
                Document(
                    id=uid,
                    tenant_id=owner.tenant_id,
                    owner_id=editor.user_id if i == 2 else owner.user_id,
                    title=f"policy-{i}.txt",
                )
            )

    path = "documents/access"
    lookup = path + "/recipients"
    query = {"kind": "user", "query": email[:6]}
    expected = [{"id": str(viewer.user_id), "label": email}]
    assert (await api.post(lookup, headers=auth, json=query)).json() == expected
    assert (await api.post(lookup, headers=guest, json=query)).status_code == 403
    assert (await api.post(lookup, headers=author, json=query)).json() == []
    exact = {"kind": "user", "query": email}
    assert (await api.post(lookup, headers=author, json=exact)).json() == expected
    assert (await api.post(lookup, headers=headers(outsider), json=exact)).json() == []
    group = (await api.post("admin/groups", headers=auth, json={"name": "HR"})).json()["id"]
    assert (await api.post(lookup, headers=auth, json={"kind": "group"})).json() == [
        {"id": group, "label": "HR"}
    ]
    (
        await api.put(f"admin/groups/{group}/members/{viewer.user_id}", headers=auth)
    ).raise_for_status()

    selected = list(map(str, ids[:2]))
    assert set((await api.get(path + "/owned", headers=auth)).json()) == set(selected)
    assert (await api.get(path + "/owned?title=policy-1", headers=auth)).json() == selected[1:]
    body = {"kind": "organization", "document_ids": selected, "enabled": True}
    for invalid in [[], selected * 2, [str(uuid4()) for _ in range(501)]]:
        assert (
            await api.put(path, headers=auth, json=body | {"document_ids": invalid})
        ).status_code == 422
    assert (await api.put(path, headers=guest, json=body)).status_code == 403
    mixed = body | {"document_ids": list(map(str, ids))}
    assert (await api.put(path, headers=auth, json=mixed)).status_code == 404
    assert (await api.get("documents", headers=guest)).json() == []
    assert (await api.put(path, headers=auth, json=body)).status_code == 204
    assert (await api.put(path, headers=author, json=body)).status_code == 404
    assert (await api.get("documents", headers=headers(outsider))).json() == []
    assert len((await api.get("documents", headers=guest)).json()) == 2
    assert (await api.get(path + "/owned", headers=author)).json() == [str(ids[2])]
    individual = body | {"kind": "user", "recipient_id": str(viewer.user_id)}
    team = body | {"kind": "group", "recipient_id": group}
    for payload in [
        individual,
        team,
        individual,
        body | {"enabled": False},
        individual | {"enabled": False},
    ]:
        (await api.put(path, headers=auth, json=payload)).raise_for_status()
    assert len((await api.get("documents", headers=guest)).json()) == 2
    assert len((await api.get("documents", headers=author)).json()) == 1
    for doc in selected:
        (grant,) = (await api.get(f"documents/{doc}/acl", headers=auth)).json()
        assert grant["label"] == "HR"
    (await api.put(path, headers=auth, json=team | {"enabled": False})).raise_for_status()
    assert (await api.get("documents", headers=guest)).json() == []
    events = (await api.get("admin/audit?limit=100", headers=auth)).json()
    assert len([e for e in events if e["action"] == "document.granted.user"]) == 2


async def test_share_across_pages_before_invitation(
    client_db: tuple[httpx.AsyncClient, Factory],
) -> None:
    api, factory = client_db
    owner = await register(api, f"{uuid4()}@example.org")
    auth = headers(owner)
    async with factory.begin() as db:
        db.add_all(
            Document(tenant_id=owner.tenant_id, owner_id=owner.user_id, title=f"doc-{i}.txt")
            for i in range(100)
        )
    ids = (await api.get("documents/access/owned", headers=auth)).raise_for_status().json()
    assert len(set(ids)) == 100
    change = {"document_ids": ids, "kind": "organization", "enabled": True}
    (await api.put("documents/access", headers=auth, json=change)).raise_for_status()
    viewer = await accept(api, await invite(api, owner, f"{uuid4()}@example.org", "viewer"))
    docs = (await api.get("documents?limit=100", headers=headers(viewer))).raise_for_status().json()
    assert {d["id"] for d in docs if d["organization_read"]} == set(ids)
    folder = (await api.post("documents/folders", headers=auth, json={"name": "Test"})).json()["id"]
    pref = {"folder_id": folder, "favorite": True}
    (await api.patch(f"documents/{ids[0]}/preferences", headers=auth, json=pref)).raise_for_status()
    selected = await api.get(
        f"documents/access/owned?folder_id={folder}&favorites=true", headers=auth
    )
    assert selected.raise_for_status().json() == ids[:1]
