"""A bounded plan/execute loop. Only the normal RAG generator can answer."""

import json
from typing import TYPE_CHECKING, TypedDict

from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import BaseModel, ValidationError

from docwatcher.dto import Result
from docwatcher.dto.search import Question
from docwatcher.exceptions import LLMUnavailable
from docwatcher.llm.planner import ToolCall, ToolMessages, ToolPlanner
from docwatcher.rag.prompts import Prompt
from docwatcher.rag.timing import measure

from .enums import AgentVars, StopReason
from .metrics import AgentRun
from .tools import DocumentTools

if TYPE_CHECKING:
    from docwatcher.rag.generation import Generator
    from docwatcher.rag.service import RetrievalService


class State(TypedDict):
    messages: ToolMessages
    pending: ToolCall | None


def _data(value: object) -> str:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True)
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
    )


async def retrieve(
    service: "RetrievalService",
    generator: "Generator",
    request: Question,
    timings: dict[str, float],
    run: AgentRun,
    *,
    access_checked: bool = False,
) -> list[Result]:
    # Verify membership and quota before preparing tools or sending anything to the planner.
    if not access_checked:
        await service.check_access("chat")
    tools = DocumentTools(service, request, timings)
    registry = tools.registry()
    schemas = [convert_to_openai_tool(tool) for tool in registry.values()]
    seen: set[tuple[str, str]] = set()
    ids: set[str] = set()

    async def invoke(name: str, args: dict[str, object]) -> object:
        if len(run.calls) >= AgentVars.MAX_CALLS:
            raise LLMUnavailable
        run.calls.append(name)
        with measure(timings, f"tool_{len(run.calls)}_ms"):
            return await registry[name].ainvoke(args)

    async def plan(state: State) -> dict[str, ToolCall | None]:
        if tools.needs_fallback and len(run.calls) == AgentVars.MAX_CALLS - 1:
            run.stop_reason = StopReason.RESERVED_SEARCH
            return {"pending": None}
        model = generator.model
        if not isinstance(model, ToolPlanner):
            raise LLMUnavailable
        async with generator.slot:
            with measure(timings, f"plan_{len(run.calls) + 1}_ms"):
                decision = await model.plan(state["messages"], schemas)
        if decision is None:
            run.stop_reason = StopReason.CONTEXT_LIMIT
            return {"pending": None}
        run.planner.add(decision.usage.prompt_tokens, decision.usage.completion_tokens)
        if decision.call is None:
            run.stop_reason = StopReason.MODEL_STOP
        return {"pending": decision.call}

    async def execute(state: State) -> State:
        call = state["pending"]
        assert call is not None
        name = call.function.name
        tool = registry.get(name)
        if tool is None:
            raise LLMUnavailable
        schema = tool.get_input_schema()
        assert issubclass(schema, BaseModel)
        try:
            args = schema.model_validate_json(call.function.arguments).model_dump(exclude_none=True)
        except ValidationError as exc:
            raise LLMUnavailable from exc
        call.function.arguments = _data(args)
        key = (name, call.function.arguments)
        if key in seen or call.id in ids:
            run.stop_reason = StopReason.DUPLICATE
            return {"pending": None, "messages": state["messages"]}
        seen.add(key)
        ids.add(call.id)
        output = await invoke(name, args)
        if len(run.calls) == AgentVars.MAX_CALLS:
            run.stop_reason = StopReason.CALL_LIMIT
        return {
            "pending": None,
            "messages": [
                *state["messages"],
                {"role": "assistant", "content": "", "tool_calls": [call.model_dump()]},
                {"role": "tool", "tool_call_id": call.id, "name": name, "content": _data(output)},
            ],
        }

    def route(state: State) -> str:
        if run.stop_reason is not None:
            return END
        return "execute" if state["pending"] else "plan"

    # No persistence or LangSmith payload tracing.
    with tracing_context(enabled=False):
        if request.compare_versions:
            # Explicit comparison never falls back to latest-version search.
            await invoke("compare_versions", {})
            run.stop_reason = StopReason.COMPARE_VERSIONS
        else:
            graph = StateGraph(State)
            graph.add_node("plan", plan)
            graph.add_node("execute", execute)
            graph.add_edge(START, "plan")
            graph.add_conditional_edges("plan", route)
            graph.add_conditional_edges("execute", route)
            instructions = str(Prompt.AGENT)
            if request.mode == "keyword":
                instructions += "\n" + Prompt.KEYWORD
            initial: State = {
                "pending": None,
                "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": _data({"question": request.question})},
                ],
            }
            await graph.compile().ainvoke(
                initial, config={"recursion_limit": 2 * AgentVars.MAX_CALLS + 2}
            )
            # A normal stop, a duplicate, or an exhausted prompt can all leave
            # us with metadata or empty rewrites. Never retry a failed tool.
            if tools.needs_fallback:
                run.fallback = True
                await invoke("search_documents", {"query": request.question})
        results = await tools.evidence()
        run.useful_calls = tools.contributing_calls(results)
        return results
