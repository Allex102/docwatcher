"""Process metrics. Labels are bounded enums, never client-supplied values."""

from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from docwatcher.config import Settings
from docwatcher.dto.search import Answer, Question

SECONDS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60, 120, 300)


def duration(name: str, description: str, *labels: str) -> Histogram:
    return Histogram(f"docwatcher_{name}_seconds", description, labels, buckets=SECONDS)


requests = Counter("docwatcher_http_requests", "HTTP responses", ["route", "method", "status"])
latency = duration("http_request_duration", "Time until HTTP response headers", "route")
rejected = Counter("docwatcher_rate_limited", "Rate limit rejections", ["policy"])
stages = duration("rag_stage_duration", "RAG pipeline stage latency", "stage")
answers = Counter("docwatcher_answers", "Completed RAG responses", ["mode", "agent", "outcome"])
tokens = Counter("docwatcher_llm_tokens", "Reported LLM tokens", ["stage", "direction"])
embeddings = Counter(
    "docwatcher_embeddings", "New embedding vectors, excluding cache hits", ["kind"]
)
jobs = duration("job_duration", "Time per processing attempt", "stage", "result")
reconcile_errors = Counter(
    "docwatcher_vector_reconcile_errors",
    "Failed vector reconciliation operations",
    ["stage", "target"],
)
published = Counter("docwatcher_kafka_published", "Acknowledged Kafka deliveries", ["queue"])
pending = Gauge("docwatcher_queue_pending", "Outstanding jobs in PostgreSQL", ["queue"])
queue_updated = Gauge("docwatcher_queue_last_update_seconds", "Last successful queue snapshot")
exports = Counter(
    "docwatcher_trace_exports", "Langfuse spans delivered to the exporter", ["result"]
)


def observe_answer(request: Question, answer: Answer) -> None:
    outcome = "conflict" if answer.has_conflict else "answered"
    if answer.insufficient_context:
        outcome = "refused"
    answers.labels(request.mode, str(request.agentic).lower(), outcome).inc()


def observe_request(route: str | None, method: str, status: int, elapsed: float) -> None:
    if method not in {"GET", "HEAD", "POST", "DELETE", "PATCH", "PUT", "OPTIONS"}:
        method = "OTHER"
    path = route or "unmatched"
    requests.labels(path, method, str(status)).inc()
    latency.labels(path).observe(elapsed)


@contextmanager
def serve(settings: Settings) -> Iterator[None]:
    if not settings.metrics_port:
        yield
        return
    server, thread = start_http_server(settings.metrics_port, addr=settings.metrics_host)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)
