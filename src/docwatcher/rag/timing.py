"""Per-request stage timings. Parallel stages measure their own elapsed time."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter


@contextmanager
def measure(timings: dict[str, float] | None, stage: str) -> Iterator[None]:
    started = perf_counter()
    try:
        yield
    finally:
        if timings is not None:
            timings[stage] = round((perf_counter() - started) * 1000, 3)
