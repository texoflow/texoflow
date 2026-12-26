"""Parts for the ``openai`` SDK: Chat Completions, which every OpenAI-compatible server speaks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from texoflow.export.parts.common import StepFailed, answered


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
    schema: dict[str, Any] | None = None,
    temperature: float = 0.0,
) -> str:
    """One call of the model. Its answer is text, which follows ``schema`` if there is one."""
    request = request_for(model, messages, system, schema, temperature)
    return answer_in(await answered(model.client.chat.completions.create(**request))).content or ""


def request_for(
    model: Model,
    messages: list[dict[str, Any]],
    system: str | None,
    schema: dict[str, Any] | None,
    temperature: float,
) -> dict[str, Any]:
    """What is sent to the model."""
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    request: dict[str, Any] = {"model": model.name, "messages": messages}
    if model.takes_temperature:
        request["temperature"] = temperature
    if schema:
        form = {"name": "output", "schema": schema, "strict": is_strict(schema)}
        request["response_format"] = {"type": "json_schema", "json_schema": form}
    return request


def answer_in(response: Any) -> Any:
    """The message in a response, unless the model gave none or declined."""
    if not response.choices:
        raise StepFailed("The model returned no answer.", again=True)
    message = response.choices[0].message
    if message.refusal and not message.content and not message.tool_calls:
        raise StepFailed(f"The model declined to answer: {message.refusal[:200]}")
    return message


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
    "answer_in",
    "chat",
    "from_model",
    "from_person",
    "request_for",
]
