"""The only part of an assistant message allowed to affect retrieval."""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from docwatcher.llm.contracts import Usage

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


@dataclass(frozen=True)
class Plan:
    """A model decision, including usage even when it chose to stop."""

    call: ToolCall | None
    usage: Usage


@runtime_checkable
class ToolPlanner(Protocol):
    async def plan(self, messages: ToolMessages, tools: ToolSchemas) -> Plan | None:
        """None means the prompt did not fit and no model call was made."""
        ...
