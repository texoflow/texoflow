"""Parts for the ``openai`` SDK that only agents with tools need."""

from __future__ import annotations

import json
from typing import Any

from texoflow.export.parts.common import StepFailed
from texoflow.export.parts.openai_sdk import Model, answer_to, in_form, request_for
from texoflow.export.parts.tool_calls import Reply, ToolCall, half_call


async def chat_with_tools(
    model: Model,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    system: str,
    schema: dict[str, Any] | None,
) -> Reply:
    """One call of a model that may ask for functions to be called."""
    request = request_for(model, messages, system, 0.0)
    if schema:
        request = in_form(request, schema)
    if tools:
        request["tools"] = [{"type": "function", "function": tool} for tool in tools]
        if model.effort_with_tools:
            request["reasoning_effort"] = model.effort_with_tools
    answer, cut_off = await answer_to(model, request)
    text = answer.content or ""
    wanted = [call for call in answer.tool_calls or [] if call.type == "function"]
    if cut_off and wanted:
        raise half_call(wanted[-1].function.name)
    calls = [
        ToolCall(call.id, call.function.name, arguments_of(call.function.arguments))
        for call in wanted
    ]
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if calls:
        asked = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in calls
        ]
        message = {"role": "assistant", "content": text or None, "tool_calls": asked}
    return Reply(text, calls, message, cut_off)


def from_tools(results: list[tuple[ToolCall, str]]) -> list[dict[str, Any]]:
    """What the functions gave back."""
    return [
        {"role": "tool", "tool_call_id": call.id, "content": result} for call, result in results
    ]


def arguments_of(given: Any) -> dict[str, Any]:
    """The arguments of a call: JSON text, or an object from some servers."""
    try:
        arguments = given if isinstance(given, dict) else json.loads(given or "null")
    except (json.JSONDecodeError, RecursionError):
        arguments = "unreadable"
    if arguments is None:  # nothing, or null: for a function that takes nothing
        return {}
    if not isinstance(arguments, dict):
        raise StepFailed("The model called a function with unreadable arguments.", again=True)
    return arguments
