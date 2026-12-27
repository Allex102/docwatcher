from dataclasses import dataclass, field

from docwatcher.llm.provider import TokenTotals

from .enums import StopReason


@dataclass
class AgentRun:
    """Request-local telemetry. No tool arguments, document names or contents."""

    calls: list[str] = field(default_factory=list)
    stop_reason: StopReason | None = None
    fallback: bool = False
    useful_calls: int = 0
    planner: TokenTotals = field(default_factory=TokenTotals)

    def fields(self) -> dict[str, object]:
        return {
            "agent_stop_reason": self.stop_reason,
            "tools": self.calls,
            "tool_calls": len(self.calls),
            "useful_tool_calls": self.useful_calls,
            "fallback_search": self.fallback,
            "planner_calls": self.planner.calls,
            "planner_prompt_tokens": self.planner.prompt,
            "planner_completion_tokens": self.planner.completion,
        }
