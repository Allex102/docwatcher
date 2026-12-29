import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from docwatcher.exceptions.base import AppError
from docwatcher.infrastructure.unit_of_work import UnitOfWork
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
    ("failure", "expected"),
    [(None, "committed"), ("app", "aborted"), ("unexpected", "aborted"), ("commit", "aborted")],
)
async def test_request_transaction(failure: str | None, expected: str) -> None:
    app = create_app()
    transactions: list[str] = []
    rows_before_commit = None

    @app.post("/transaction")
    async def transaction() -> None:
        nonlocal rows_before_commit
        async with UnitOfWork(app.state.session_factory).transaction() as tx:
            session = tx.tenants.db
            # Exercise the migrated schema without reading or writing user data.
            await session.execute(select(Tenant).limit(0))
            result = await session.execute(text("SELECT pg_current_xact_id()::text"))
            transactions.append(result.scalar_one())
            # Issue a real write, isolated to this transaction even on success.
            await session.execute(
                text(
                    "CREATE TEMP TABLE tx_probe (n int UNIQUE DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP"
                )
            )
            await session.execute(text("INSERT INTO tx_probe VALUES (1)"))
            if failure == "app":
                raise AppError("synthetic transaction error")
            if failure == "unexpected":
                raise RuntimeError("synthetic transaction error")
            if failure == "commit":
                # The duplicate is valid until the transaction exits.
                await session.execute(text("INSERT INTO tx_probe VALUES (1)"))
                rows_before_commit = await session.scalar(text("SELECT count(*) FROM tx_probe"))

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/transaction")
            if failure == "commit":
                assert rows_before_commit == 2
            assert response.status_code == (500 if failure else 200)
            assert "synthetic transaction error" not in response.text
            assert "tx_probe" not in response.text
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


async def test_shutdown_closes_pooled_postgres_connection() -> None:
    app = create_app()
    async with app.router.lifespan_context(app):
        async with app.state.engine.connect() as conn:
            raw = await conn.get_raw_connection()
            driver = raw.driver_connection
        assert not driver.is_closed()
    assert driver.is_closed()
