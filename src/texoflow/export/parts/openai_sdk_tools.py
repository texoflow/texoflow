"""Parts for the ``openai`` SDK that only agents with tools need."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from texoflow.export.parts.common import StepFailed
from texoflow.export.parts.openai_sdk import Model, answer_in, request_for


@dataclass(frozen=True)
class ToolCall:
    """A model asks for a function to be called."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Reply:
    """What a model answered: text, or functions it wants to have called first."""

    text: str
    calls: list[ToolCall]
    message: dict[str, Any]
    """The answer in the SDK's own form: the next call has to repeat it."""


async def chat_with_tools(
    model: Model,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    system: str,
    schema: dict[str, Any] | None,
) -> Reply:
    """One call of a model that may ask for functions to be called."""
    request = request_for(model, messages, system, schema, 0.0)
    if tools:
        request["tools"] = [{"type": "function", "function": tool} for tool in tools]
        if model.effort_with_tools:
            request["reasoning_effort"] = model.effort_with_tools
    answer = answer_in(await model.client.chat.completions.create(**request))
    text = answer.content or ""
    calls = [
        ToolCall(call.id, call.function.name, arguments_of(call.function.arguments))
        for call in answer.tool_calls or []
        if call.type == "function"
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
    return Reply(text, calls, message)


def from_tools(results: list[tuple[ToolCall, str]]) -> list[dict[str, Any]]:
    """What the functions gave back."""
    return [
        {"role": "tool", "tool_call_id": call.id, "content": result} for call, result in results
    ]


def arguments_of(text: str | None) -> dict[str, Any]:
    """The arguments of a call, which the model writes as JSON."""
    try:
        arguments = json.loads(text or "{}")
    except (json.JSONDecodeError, RecursionError):
        arguments = None
    if not isinstance(arguments, dict):
        raise StepFailed("The model called a function with unreadable arguments.", again=True)
    return arguments
