"""Per-request stage timings. Parallel stages measure their own elapsed time."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

from docwatcher.observability import metrics, tracing


@contextmanager
def measure(timings: dict[str, float] | None, stage: str) -> Iterator[None]:
    name = stage.removesuffix("_ms")
    started = perf_counter()
    try:
        with tracing.stage(name):
            yield
    finally:
        elapsed = perf_counter() - started
        metrics.stages.labels(name).observe(elapsed)
        if timings is not None:
            timings[stage] = round(elapsed * 1000, 3)
