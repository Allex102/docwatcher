"""Opt-in OTLP export to Langfuse. Never export prompts, responses or exceptions."""

import asyncio
import json
from base64 import b64encode
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Literal

from fastapi import Request
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult

from docwatcher import __version__
from docwatcher.config import Settings

from . import metrics

_current: ContextVar[trace.Tracer | None] = ContextVar("docwatcher_tracer", default=None)


class Exporter(OTLPSpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        result = super().export(spans)
        metrics.exports.labels(result.name.lower()).inc(len(spans))
        return result


@asynccontextmanager
async def langfuse(config: Settings) -> AsyncIterator[trace.Tracer | None]:
    if not config.langfuse_enabled or config.app_env == "testing":
        yield None
        return
    assert config.langfuse_base_url and config.langfuse_public_key and config.langfuse_secret_key
    public = config.langfuse_public_key.get_secret_value()
    secret = config.langfuse_secret_key.get_secret_value()
    auth = b64encode(f"{public}:{secret}".encode()).decode("ascii")
    exporter = Exporter(
        endpoint=str(config.langfuse_base_url).rstrip("/") + "/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {auth}"},
        timeout=3,
    )
    # No global provider or auto-instrumentation. Resource.create would include
    # environment and host metadata, so explicitly allow only service fields.
    provider = TracerProvider(
        resource=Resource({"service.name": "docwatcher", "service.version": __version__}),
        shutdown_on_exit=False,
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            exporter, max_queue_size=512, max_export_batch_size=64, schedule_delay_millis=1000
        )
    )
    try:
        yield provider.get_tracer("docwatcher.rag")
    finally:
        await asyncio.to_thread(provider.shutdown)


@contextmanager
def operation(
    request: Request, name: Literal["search", "chat"], mode: str, rerank: bool, agent: bool = False
) -> Iterator[None]:
    tracer: trace.Tracer | None = request.app.state.tracer
    if tracer is None:
        yield
        return
    token = _current.set(tracer)
    try:
        with tracer.start_as_current_span(
            "rag." + name,
            context=Context(),
            record_exception=False,
            set_status_on_exception=False,
            attributes={"rag.mode": mode, "rag.rerank": rerank, "rag.agent": agent},
        ) as span:
            request.state.trace_id = trace.format_trace_id(span.get_span_context().trace_id)
            try:
                yield
            except BaseException:
                span.set_status(trace.StatusCode.ERROR)
                raise
    finally:
        _current.reset(token)


@contextmanager
def stage(name: str) -> Iterator[None]:
    tracer = _current.get()
    if tracer is None:
        yield
        return
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield
        except BaseException:
            span.set_status(trace.StatusCode.ERROR)
            raise


def usage(
    kind: Literal["planner", "generation"], model: str, prompt: int | None, completion: int | None
) -> None:
    counts = {}
    for direction, value in (("input", prompt), ("output", completion)):
        if value is not None:
            counts[direction] = value
            metrics.tokens.labels(kind, direction).inc(value)
    if _current.get() is not None:
        span = trace.get_current_span()
        span.set_attribute("langfuse.observation.type", "generation")
        span.set_attribute("langfuse.observation.model.name", model)
        span.set_attribute("langfuse.observation.usage_details", json.dumps(counts))
        for direction, count in counts.items():
            span.set_attribute(f"gen_ai.usage.{direction}_tokens", count)
