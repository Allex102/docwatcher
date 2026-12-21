import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from docwatcher.main import create_app
from docwatcher.middleware.request_logging import logger


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
async def test_health_checks(connected: bool, level: int, caplog: pytest.LogCaptureFixture) -> None:
    app = create_app()
    caplog.set_level(level, logger=logger.name)
    engine = MagicMock()
    connection = AsyncMock()
    engine.connect.return_value.__aenter__.return_value = connection
    if not connected:
        connection.execute.side_effect = ConnectionError("connection refused")
    app.state.engine = engine

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        engine.connect.assert_not_called()
        response = await client.get("/health/ready")
        assert response.status_code == (200 if connected else 503)
        connection.execute.assert_awaited_once()
        if not connected:
            assert response.json() == {
                "code": "database_unavailable",
                "detail": "Database unavailable",
                "request_id": response.headers["X-Request-ID"],
            }

    records = [r for r in caplog.records if r.name == logger.name]
    expected = []
    if level == logging.DEBUG:
        expected.append(("/health", logging.DEBUG))
        if connected:
            expected.append(("/health/ready", logging.DEBUG))
    if not connected:
        expected.append(("/health/ready", logging.ERROR))
    assert [(json.loads(r.getMessage())["route"], r.levelno) for r in records] == expected
    assert all("connection refused" not in r.getMessage() for r in records)


@pytest.mark.parametrize("state", ["ready", "offline", "fresh", "missing"])
async def test_storage_readiness(state: str) -> None:
    from docwatcher.documents.storage import StorageUnavailable

    app = create_app()
    connection = AsyncMock()
    connection.scalar.return_value = None if state == "fresh" else "known-version"
    app.state.engine = MagicMock()
    app.state.engine.connect.return_value.__aenter__.return_value = connection
    storage = app.state.storage = MagicMock()
    storage.bucket_exists.return_value = state == "ready"
    if state == "offline":
        storage.bucket_exists.side_effect = StorageUnavailable
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        storage.bucket_exists.assert_not_called()
        response = await client.get("/health/ready")
        storage.bucket_exists.assert_called_once()
        if state in {"offline", "missing"}:
            assert response.status_code == 503
            assert response.json()["code"] == "storage_unavailable"
        else:
            assert response.status_code == 200
