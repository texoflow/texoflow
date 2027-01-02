"""Parts for the ``anthropic`` SDK: Claude models, through the Messages API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from texoflow.export.parts.common import StepFailed, answered


@dataclass(frozen=True)
class Model:
    """A Claude model: the connection to use and its name there."""

    client: AsyncAnthropic
    name: str


async def chat(
    model: Model,
    messages: list[dict[str, Any]],
    *,
    system: str | None = None,
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """One call of the model: its answer, and whether that was cut off at its length limit."""
    del temperature  # Claude models refuse requests that set one
    request = request_for(model, messages, system)
    return text_in(await answered(model.client.messages.create(**request)))


async def chat_for_json(
    model: Model,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
    *,
    system: str | None = None,
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """The same for an answer that has to follow ``schema``."""
    del temperature  # Claude models refuse requests that set one
    request = in_form(request_for(model, messages, system), schema)
    return text_in(await answered(model.client.messages.create(**request)))


def request_for(model: Model, messages: list[dict[str, Any]], system: str | None) -> dict[str, Any]:
    """What is sent to the model."""
    request: dict[str, Any] = {
        "model": model.name,
        "max_tokens": 16_000,
        "messages": [message for message in messages if message["content"]],
    }
    if system:
        request["system"] = system
    return request


def in_form(request: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """The request, for an answer that follows ``schema``."""
    if can_enforce(schema):
        return request | {"output_config": {"format": {"type": "json_schema", "schema": schema}}}
    form = json.dumps(schema, ensure_ascii=False)
    wish = f"Reply with only a JSON object that matches this JSON Schema:\n{form}"
    system = request.get("system")
    return request | {"system": f"{system}\n\n{wish}" if system else wish}


def text_in(response: Any) -> tuple[str, bool]:
    """The text of a response, unless the model declined, and whether it was cut off."""
    if response.stop_reason == "refusal":
        raise StepFailed("The model declined this request.")
    text = "".join(block.text for block in response.content if block.type == "text")
    cut_off = response.stop_reason in {"max_tokens", "model_context_window_exceeded"}
    called = any(block.type == "tool_use" for block in response.content)
    if called and response.stop_reason == "schema_enforcement_failed":
        raise StepFailed(
            "The model's tool call did not fit its schema, so it was not run.", again=True
        )
    if cut_off and not called and not text.strip():
        raise StepFailed("The model reached its length limit before it wrote anything.")
    return text, cut_off


def from_person(text: str) -> dict[str, Any]:
    """What we say to the model."""
    return {"role": "user", "content": text}


def from_model(text: str) -> dict[str, Any]:
    """The model's own answer, which the next call has to repeat."""
    return {"role": "assistant", "content": text}


def can_enforce(schema: dict[str, Any]) -> bool:
    """Whether Anthropic can hold the model to this schema: every object has to list its fields."""
    if schema.get("type") == "object" and "properties" not in schema:
        return False
    inside = [*schema.get("properties", {}).values()]
    if "items" in schema:
        inside.append(schema["items"])
    return all(can_enforce(inner) for inner in inside)


__all__ = [
    "AsyncAnthropic",
    "DefaultAsyncHttpxClient",
    "Model",
    "chat",
    "chat_for_json",
    "from_model",
    "from_person",
    "in_form",
    "request_for",
    "text_in",
]
