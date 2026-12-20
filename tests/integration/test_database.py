import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from docwatcher.database import SessionDep
from docwatcher.exceptions.base import AppError
from docwatcher.main import create_app
from docwatcher.models import Tenant

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        os.getenv("RUN_POSTGRES_TESTS") != "1",
        reason="Use make test-integration with PostgreSQL running",
    ),
]


@pytest.mark.parametrize(
    ("fail", "expected"), [(False, "committed"), (True, "aborted")]
)
async def test_request_transaction(fail: bool, expected: str) -> None:
    app = create_app()
    transactions: list[str] = []

    @app.post("/transaction")
    async def transaction(session: SessionDep) -> None:
        # Exercise the migrated schema without reading or writing user data.
        await session.execute(select(Tenant).limit(0))
        result = await session.execute(text("SELECT pg_current_xact_id()::text"))
        transactions.append(result.scalar_one())
        if fail:
            raise AppError

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/transaction")
            assert response.status_code == (500 if fail else 200)
            assert (await client.get("/health/ready")).status_code == 200
        async with app.state.engine.connect() as conn:
            status = await conn.scalar(
                text("SELECT pg_xact_status(CAST(CAST(:xid AS text) AS xid8))"),
                {"xid": transactions[0]},
            )
            assert status == expected


async def test_missing_database_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_NAME", "docwatcher_missing_database_for_readiness_test")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/health/ready")
        assert response.status_code == 503
        assert response.json()["code"] == "database_unavailable"
        assert (await client.get("/health")).status_code == 200
