from dataclasses import dataclass
from typing import Protocol

Messages = list[dict[str, str]]


@dataclass(frozen=True)
class Generation:
    content: str
    finish_reason: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens_per_second: float | None = None


class LanguageModel(Protocol):
    async def count_tokens(self, messages: Messages) -> int: ...

    async def complete(self, messages: Messages, schema: dict[str, object]) -> Generation: ...


@dataclass
class TokenTotals:
    """One stage of a single request. A missing count makes its total unknown."""

    calls: int = 0
    prompt: int | None = 0
    completion: int | None = 0

    def add(self, prompt: int | None, completion: int | None) -> None:
        self.calls += 1
        self.prompt = (
            self.prompt + prompt if self.prompt is not None and prompt is not None else None
        )
        self.completion = (
            self.completion + completion
            if self.completion is not None and completion is not None
            else None
        )
