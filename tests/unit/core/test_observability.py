"""Public HTTP limits, isolated Prometheus socket and a real local OTLP receiver."""

import asyncio
from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from prometheus_client.parser import text_string_to_metric_families
from pydantic import AnyHttpUrl, SecretStr, ValidationError

from docwatcher.config import Settings
from docwatcher.dependencies import get_rag_service
from docwatcher.dto.search import Answer, Question
from docwatcher.infrastructure.llama_cpp import LlamaCpp
from docwatcher.main import create_app
from docwatcher.middleware.limits import Bucket, RateLimited
from docwatcher.rag.citations import abstain
from docwatcher.rag.timing import measure


def test_token_bucket_refill_capacity_and_expiry() -> None:
    bucket = Bucket(2, capacity=2)
    bucket.charge("alice", 0)
    bucket.charge("alice", 0)
    bucket.charge("bob", 1)
    with pytest.raises(RateLimited) as error:
        bucket.charge("alice", 7.5)
    assert error.value.retry_after == 23
    with pytest.raises(RateLimited):
        bucket.charge("carl", 9)
    with pytest.raises(RateLimited):
        bucket.charge("alice", 29)
    bucket.charge("alice", 30)
    bucket.charge("carl", 61)
    assert len(bucket.clients) == 2


async def test_public_limits_and_probe_exemption() -> None:
    app = create_app(
        Settings(
            _env_file="env.example",
            jwt_secret_key=SecretStr("x" * 32),
            auth_requests_per_minute=1,
            api_requests_per_minute=3,
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
    ):
        assert (await api.post("/api/v1/auth/login", json={})).status_code == 422
        blocked = await api.post(
            "/api/v1/auth/register", json={}, headers={"X-Forwarded-For": "203.0.113.8"}
        )
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "rate_limited"
        assert blocked.json()["request_id"] == blocked.headers["X-Request-ID"]
        assert 0 < int(blocked.headers["retry-after"]) <= 60
        assert (await api.get("/api/v1/documents")).status_code == 401
        global_limit = await api.get("/api/v1/documents")
        assert global_limit.status_code == 429
        assert global_limit.json()["code"] == "rate_limited"
        assert int(global_limit.headers["retry-after"]) > 0
        assert (await api.get("/health")).status_code == 200
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("203.0.113.8", 9123)),
            base_url="http://test",
        ) as another:
            assert (await another.post("/api/v1/auth/login", json={})).status_code == 422


async def test_metrics_private_socket_and_cardinality(unused_tcp_port: int) -> None:
    config = Settings(
        _env_file="env.example",
        metrics_port=unused_tcp_port,
        metrics_host="127.0.0.1",
        langfuse_enabled=False,
    )
    app = create_app(config)
    marker = "sensitive-private-marker"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        httpx.AsyncClient(trust_env=False) as scraper,
    ):
        assert (await api.get("/metrics")).status_code == 404
        await api.get("/api/v1/documents/" + marker, headers={"X-Request-ID": marker})
        await api.request("UNKNOWN" + marker, "/" + marker)
        response = await scraper.get(f"http://127.0.0.1:{unused_tcp_port}/metrics")
        text = response.raise_for_status().text
        assert marker not in text.lower()
        samples = [s for family in text_string_to_metric_families(text) for s in family.samples]
        assert any(
            s.name == "docwatcher_http_requests_total"
            and s.labels["route"] == "/api/v1/documents/{document_id}"
            for s in samples
        )
        assert any(
            s.name == "docwatcher_http_requests_total" and s.labels["method"] == "OTHER"
            for s in samples
        )
        assert any(s.name == "docwatcher_http_request_duration_seconds_bucket" for s in samples)
        assert app.state.tracer is None
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", unused_tcp_port)


@pytest.mark.parametrize(
    "url", ["http://external.example", "https://u:pass@example.org", "https://example.org/?q=test"]
)
def test_langfuse_settings(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(
            _env_file="env.example",
            langfuse_enabled=True,
            langfuse_base_url=AnyHttpUrl(url),
            langfuse_public_key=SecretStr("public"),
            langfuse_secret_key=SecretStr("hidden-value"),
        )
    assert "hidden-value" not in str(error.value)


@pytest.mark.parametrize("receiver_status", [200, 401])
async def test_langfuse_export_is_private_and_nonblocking(receiver_status: int) -> None:
    received: list[tuple[str, str, bytes]] = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, self.headers["Authorization"], data))
            self.send_response(receiver_status)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings = Settings(
        _env_file="env.example",
        app_env="development",
        langfuse_enabled=True,
        langfuse_base_url=AnyHttpUrl(f"http://127.0.0.1:{server.server_port}"),
        langfuse_public_key=SecretStr("public"),
        langfuse_secret_key=SecretStr("hidden-value"),
    )
    app = create_app(settings)
    marker = "private-words"
    payload = {
        "choices": [{"finish_reason": "stop", "message": {"content": marker}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 4},
    }

    async def answer(question: Question) -> Answer:
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        async with httpx.AsyncClient(transport=transport, base_url="http://model") as client:
            with measure({}, "llm_ms"):
                await LlamaCpp(client, settings).complete(
                    [{"role": "user", "content": question.question}], {}
                )
                if question.agentic:
                    raise RuntimeError(marker)
        return abstain("no_results")

    app.dependency_overrides[get_rag_service] = lambda: Mock(answer=AsyncMock(side_effect=answer))
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api,
        ):
            results = [
                await api.post(
                    "/api/v1/chat/completions",
                    headers={"X-Request-ID": marker},
                    json={"question": marker, "agentic": flag},
                )
                for flag in (False, True)
            ]
            assert [r.status_code for r in results] == [200, 500]
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join()
    assert received
    spans = []
    for path, auth, body in received:
        assert path == "/api/public/otel/v1/traces"
        assert auth == "Basic " + b64encode(b"public:hidden-value").decode()
        assert marker.encode() not in body and b"hidden-value" not in body
        for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
            for scope in resource.scope_spans:
                spans.extend(scope.spans)
    assert len(spans) == 4
    for result in results:
        trace_id = result.headers["X-Trace-ID"]
        root, child = sorted(
            [s for s in spans if s.trace_id.hex() == trace_id], key=lambda s: len(s.parent_span_id)
        )
        assert root.name == "rag.chat" and child.name == "llm"
        assert child.parent_span_id == root.span_id
        assert not child.events and not root.events
        assert (child.status.code == 2) == (result.status_code == 500)
        attrs = {a.key: a.value for a in child.attributes}
        assert attrs["gen_ai.usage.input_tokens"].int_value == 12
        assert attrs["gen_ai.usage.output_tokens"].int_value == 4
