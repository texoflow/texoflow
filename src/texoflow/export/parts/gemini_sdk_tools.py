"""Parts for the ``google-genai`` SDK that only agents with tools need."""

from __future__ import annotations

import json
from typing import Any

from texoflow.export.parts.gemini_sdk import (
    Model,
    from_model,
    in_form,
    parts_of_answer,
    settings_for,
    text_in,
)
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
    settings = settings_for(model, system, 0.0)
    if tools:  # not every Gemini model takes a schema along with functions
        functions = [
            {
                "name": tool["name"],
                "description": tool["description"],
                "parameters_json_schema": tool["parameters"],
            }
            for tool in tools
        ]
        settings["tools"] = [{"function_declarations": functions}]
    elif schema:
        settings = in_form(settings, schema)
    parts, cut_off = await parts_of_answer(model, messages, settings)
    text = text_in(parts)
    calls: list[ToolCall] = []
    said: list[dict[str, Any]] = [{"text": text}] if text else []
    for number, part in enumerate(parts):
        if asked := part.function_call:
            call = ToolCall(asked.id or f"call_{number}", asked.name or "", dict(asked.args or {}))
            calls.append(call)
            again = {"id": call.id, "name": call.name, "args": call.arguments}
            # The signature stands for the model's thoughts, and has to come back unchanged.
            said.append({"function_call": again, "thought_signature": part.thought_signature})
    if cut_off and calls:
        raise half_call(calls[-1].name)
    message = {"role": "model", "parts": said} if calls else from_model(text)
    return Reply(text, calls, message, cut_off)


def from_tools(results: list[tuple[ToolCall, str]]) -> list[dict[str, Any]]:
    """What the functions gave back."""
    parts = []
    for call, result in results:
        try:
            value = json.loads(result)
        except json.JSONDecodeError:
            value = result
        response = value if isinstance(value, dict) else {"result": value}
        answer = {"id": call.id, "name": call.name, "response": response}
        parts.append({"function_response": answer})
    return [{"role": "user", "parts": parts}]
