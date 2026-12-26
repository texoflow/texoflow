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
    schema: dict[str, Any] | None = None,
    temperature: float = 0.0,
) -> str:
    """One call of the model. Its answer is text, which follows ``schema`` if there is one."""
    del temperature  # Claude models refuse requests that set one
    request = request_for(model, messages, system, schema)
    return text_in(await answered(model.client.messages.create(**request)))


def request_for(
    model: Model,
    messages: list[dict[str, Any]],
    system: str | None,
    schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """What is sent to the model."""
    request: dict[str, Any] = {
        "model": model.name,
        "max_tokens": 16_000,
        "messages": [message for message in messages if message["content"]],
    }
    if schema and can_enforce(schema):
        request["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    elif schema:
        form = json.dumps(schema, ensure_ascii=False)
        wish = f"Reply with only a JSON object that matches this JSON Schema:\n{form}"
        system = f"{system}\n\n{wish}" if system else wish
    if system:
        request["system"] = system
    return request


def text_in(response: Any) -> str:
    """The text of a response, unless the model declined."""
    if response.stop_reason == "refusal":
        raise StepFailed("The model declined this request.")
    return "".join(block.text for block in response.content if block.type == "text")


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
    "from_model",
    "from_person",
    "request_for",
    "text_in",
]
