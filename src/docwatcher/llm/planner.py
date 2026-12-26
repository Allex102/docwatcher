"""The only part of an assistant message allowed to affect retrieval."""

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

type ToolMessages = list[dict[str, object]]
type ToolSchemas = list[dict[str, object]]


class Function(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z_]{1,48}$")
    arguments: str = Field(max_length=8192)


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    type: Literal["function"]
    function: Function


@runtime_checkable
class ToolPlanner(Protocol):
    async def plan(self, messages: ToolMessages, tools: ToolSchemas) -> ToolCall | None: ...
