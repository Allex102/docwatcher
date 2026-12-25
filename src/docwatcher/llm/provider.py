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
