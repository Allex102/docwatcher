from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from docwatcher.main import app


@pytest.mark.parametrize("connected", [True, False])
async def test_health_checks(monkeypatch, connected):
    engine = MagicMock()
    connection = AsyncMock()
    engine.connect.return_value.__aenter__.return_value = connection
    if not connected:
        connection.execute.side_effect = ConnectionError("connection refused")
    monkeypatch.setattr(app.state, "engine", engine, raising=False)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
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
