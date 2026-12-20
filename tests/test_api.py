import json
import logging
from uuid import UUID

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from docwatcher.main import create_app
from docwatcher.middleware.request_logging import logger


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/missing", 404, "http_error"),
        ("POST", "/health", 405, "http_error"),
        ("GET", "/items/not-an-integer", 422, "validation_error"),
        ("GET", "/items/1", 500, "internal_error"),
    ],
)
async def test_error_contract(
    method: str,
    path: str,
    status: int,
    code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()

    @app.get("/items/{item_id}")
    async def get_item(item_id: int) -> None:
        raise RuntimeError(f"private exception text {item_id}") from ValueError("private cause")

    with caplog.at_level(logging.INFO, logger=logger.name):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.request(
                method,
                path,
                params={"search": "private query"},
                headers={"X-Request-ID": "test.id-12"},
            )

    assert response.status_code == status
    body = response.json()
    assert body["code"] == code
    assert body["request_id"] == response.headers["X-Request-ID"] == "test.id-12"
    if status == 405:
        assert "GET" in response.headers["Allow"]
    records = [r for r in caplog.records if r.name == logger.name]
    assert len(records) == 1
    message = records[0].getMessage()
    event = json.loads(message)
    assert event["request_id"] == body["request_id"]
    assert event["status"] == status
    assert event["duration_ms"] >= 0
    assert "private" not in message + response.text
    if status == 500:
        assert event["route"] == "/items/{item_id}"
        assert event["error_type"] == "RuntimeError"
        assert event["error_location"].startswith("test_api.py:")
        assert event["cause_type"] == "ValueError"
        assert 1 <= len(event["stack"]) <= 8
        assert event["stack"][-1].endswith(" in get_item")


async def test_request_ids_are_generated_for_missing_or_invalid_headers() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        first = await client.get("/health")
        second = await client.get("/health", headers={"X-Request-ID": "untrusted value"})
    assert UUID(first.headers["X-Request-ID"]) != UUID(second.headers["X-Request-ID"])


@pytest.mark.parametrize("status", [401, 500])
async def test_sensitive_http_errors_are_not_exposed(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app()
    marker = "sensitive-test-marker"

    @app.post("/private/{key}")
    async def fail(key: str) -> None:
        raise HTTPException(
            status,
            detail={"password": key},
            headers={"X-Internal-Token": key, "WWW-Authenticate": "Bearer"},
        )

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/private/{marker}",
                params={"token": marker},
                headers={"Authorization": f"Bearer {marker}"},
                json={"password": marker},
            )

    assert response.status_code == status
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert marker not in str(response.headers) + response.text
    messages = [r.getMessage() for r in caplog.records if r.name == logger.name]
    assert len(messages) == 1
    assert marker not in messages[0]
    assert json.loads(messages[0])["route"] == "/private/{key}"


async def test_unexpected_error_without_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()

    @app.get("/failure")
    async def fail() -> None:
        raise RuntimeError("synthetic exception")

    monkeypatch.setattr("docwatcher.middleware.request_logging.extract_tb", lambda *a, **kw: [])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/failure")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "synthetic exception" not in response.text
