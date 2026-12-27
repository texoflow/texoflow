"""Parts for the ``anthropic`` SDK that only agents with tools need."""

from __future__ import annotations

from typing import Any

from texoflow.export.parts.anthropic_sdk import Model, from_model, in_form, request_for, text_in
from texoflow.export.parts.common import answered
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
    request = request_for(model, messages, system)
    if schema:
        request = in_form(request, schema)
    if tools:
        request["tools"] = [
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": tool["parameters"],
            }
            for tool in tools
        ]
    response = await answered(model.client.messages.create(**request))
    text, cut_off = text_in(response)
    calls = [
        ToolCall(block.id, block.name, dict(block.input))
        for block in response.content
        if block.type == "tool_use"
    ]
    if cut_off and calls:
        raise half_call(calls[-1].name)
    if not calls:
        return Reply(text, [], from_model(text), cut_off)
    # With its thinking: that has to come back unchanged, and in this order.
    blocks = [block.model_dump(mode="json", exclude_none=True) for block in response.content]
    return Reply(text, calls, {"role": "assistant", "content": blocks})


def from_tools(results: list[tuple[ToolCall, str]]) -> list[dict[str, Any]]:
    """What the functions gave back."""
    blocks = [
        {"type": "tool_result", "tool_use_id": call.id, "content": result}
        for call, result in results
    ]
    return [{"role": "user", "content": blocks}]
