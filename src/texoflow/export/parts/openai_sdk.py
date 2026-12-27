"""Parts for the ``openai`` SDK: Chat Completions, which every OpenAI-compatible server speaks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from texoflow.export.parts.common import StepFailed, answered, warn_of_half


@dataclass(frozen=True)
class Model:
    """A model: the server it runs on and its name there."""

    client: AsyncOpenAI
    name: str
    takes_temperature: bool = True
    effort_with_tools: str | None = None


async def chat(
    model: Model,
    messages: list[dict[str, Any]],
    *,
    system: str | None = None,
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """One call of the model: its answer, and whether that was cut off at its length limit."""
    request = request_for(model, messages, system, temperature)
    message, cut_off = await answer_to(model, request)
    return message.content or "", cut_off


async def chat_for_json(
    model: Model,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
    *,
    system: str | None = None,
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """The same for an answer that has to follow ``schema``."""
    request = in_form(request_for(model, messages, system, temperature), schema)
    message, cut_off = await answer_to(model, request)
    return message.content or "", cut_off


def request_for(
    model: Model, messages: list[dict[str, Any]], system: str | None, temperature: float
) -> dict[str, Any]:
    """What is sent to the model."""
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    request: dict[str, Any] = {"model": model.name, "messages": messages}
    if model.takes_temperature:
        request["temperature"] = temperature
    return request


def in_form(request: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """The request, for an answer that follows ``schema``."""
    form = {"name": "output", "schema": schema, "strict": is_strict(schema)}
    return request | {"response_format": {"type": "json_schema", "json_schema": form}}


async def answer_to(model: Model, request: dict[str, Any]) -> tuple[Any, bool]:
    """The model's message, if it gives one, and whether that was cut off."""
    response: Any = await answered(model.client.chat.completions.create(**request))
    if not response.choices:
        raise StepFailed("The model returned no answer.", again=True)
    message, reason = response.choices[0].message, response.choices[0].finish_reason
    if not (message.content or "").strip() and not message.tool_calls:
        if message.refusal:
            raise StepFailed(f"The model declined to answer: {message.refusal[:200]}")
        if reason == "content_filter":
            raise StepFailed("The answer was held back (by a content filter).")
        if reason == "length":
            raise StepFailed("The model reached its length limit before it wrote anything.")
    if reason == "content_filter" and (message.content or "").strip():
        warn_of_half(model.name, "was ended by a content filter")
    return message, reason == "length"


def from_person(text: str) -> dict[str, Any]:
    """What we say to the model."""
    return {"role": "user", "content": text}


def from_model(text: str) -> dict[str, Any]:
    """The model's own answer, which the next call has to repeat."""
    return {"role": "assistant", "content": text}


def is_strict(schema: dict[str, Any]) -> bool:
    """Whether OpenAI can hold the model to this schema: every field required, no others."""
    if schema.get("type") == "object":
        fields = schema.get("properties", {})
        closed = schema.get("additionalProperties") is False
        all_required = set(schema.get("required", [])) == set(fields)
        return closed and all_required and all(is_strict(inner) for inner in fields.values())
    if schema.get("type") == "array" and "items" in schema:
        return is_strict(schema["items"])
    return True


__all__ = [
    "AsyncOpenAI",
    "DefaultAsyncHttpxClient",
    "Model",
    "answer_to",
    "chat",
    "chat_for_json",
    "from_model",
    "from_person",
    "in_form",
    "request_for",
]
