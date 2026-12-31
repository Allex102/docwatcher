"""Per-request notifications. Never publish unvalidated model output."""

from collections.abc import Callable
from contextvars import ContextVar

listener: ContextVar[Callable[[str, int], None] | None] = ContextVar("listener", default=None)


def notify(stage: str, count: int = 0) -> None:
    if callback := listener.get():
        callback(stage, count)
