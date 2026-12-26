"""Parts for the ``google-genai`` SDK: Gemini models."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from google import genai
from google.genai import types
from google.genai.client import AsyncClient

from texoflow.export.parts.common import answered


@dataclass(frozen=True)
class Model:
    """A Gemini model: the connection to use and its name there."""

    client: AsyncClient
    name: str
    takes_temperature: bool = True


@asynccontextmanager
async def connect(*, base_url: str, api_key: str, timeout: float) -> AsyncIterator[AsyncClient]:
    """A connection to Gemini, closed at the end. The key never follows a redirect elsewhere."""
    async with httpx2.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as http:
        options = types.HttpOptions(
            base_url=base_url,
            timeout=int(timeout * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
            httpx_async_client=http,
        )
        gemini = genai.Client(vertexai=False, api_key=api_key, http_options=options)
        async with gemini.aio as client:
            yield client


async def chat(
    model: Model,
    messages: list[dict[str, Any]],
    *,
    system: str | None = None,
    schema: dict[str, Any] | None = None,
    temperature: float = 0.0,
) -> str:
    """One call of the model. Its answer is text, which follows ``schema`` if there is one."""
    settings = settings_for(model, system, temperature)
    if schema:
        settings |= {"response_mime_type": "application/json", "response_json_schema": schema}
    return text_in(await parts_of_answer(model, messages, settings))


async def parts_of_answer(
    model: Model, messages: list[dict[str, Any]], settings: dict[str, Any]
) -> list[types.Part]:
    """Call the model. Its answer comes in parts: thoughts, texts, functions to call."""
    contents: Any = messages
    config = types.GenerateContentConfig(**settings)
    response = await answered(
        model.client.models.generate_content(model=model.name, contents=contents, config=config)
    )
    first = response.candidates[0].content if response.candidates else None
    return first.parts or [] if first else []


def settings_for(model: Model, system: str | None, temperature: float) -> dict[str, Any]:
    """What is sent to the model besides the messages."""
    # Without this, the SDK would call Python functions by itself.
    settings: dict[str, Any] = {"automatic_function_calling": {"disable": True}}
    if model.takes_temperature:
        settings["temperature"] = temperature
    if system:
        settings["system_instruction"] = system
    return settings


def text_in(parts: list[types.Part]) -> str:
    """The text of an answer, without the model's thoughts."""
    return "".join(
        part.text for part in parts if part.text and not part.thought and not part.function_call
    )


def from_person(text: str) -> dict[str, Any]:
    """What we say to the model."""
    return {"role": "user", "parts": [{"text": text}]}


def from_model(text: str) -> dict[str, Any]:
    """The model's own answer, which the next call has to repeat."""
    return {"role": "model", "parts": [{"text": text}]}


__all__ = [
    "Model",
    "chat",
    "connect",
    "from_model",
    "from_person",
    "parts_of_answer",
    "settings_for",
    "text_in",
]
