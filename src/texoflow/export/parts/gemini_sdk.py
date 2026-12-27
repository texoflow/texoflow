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

from texoflow.export.parts.common import StepFailed, answered, warn_of_half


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
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """One call of the model: its answer, and whether that was cut off at its length limit."""
    settings = settings_for(model, system, temperature)
    parts, cut_off = await parts_of_answer(model, messages, settings)
    return text_in(parts), cut_off


async def chat_for_json(
    model: Model,
    messages: list[dict[str, Any]],
    schema: dict[str, Any],
    *,
    system: str | None = None,
    temperature: float = 0.0,
) -> tuple[str, bool]:
    """The same for an answer that has to follow ``schema``."""
    settings = in_form(settings_for(model, system, temperature), schema)
    parts, cut_off = await parts_of_answer(model, messages, settings)
    return text_in(parts), cut_off


def in_form(settings: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """The settings for an answer that follows ``schema``."""
    form = {"response_mime_type": "application/json", "response_json_schema": schema}
    return settings | form


FILTERED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


async def parts_of_answer(
    model: Model, messages: list[dict[str, Any]], settings: dict[str, Any]
) -> tuple[list[types.Part], bool]:
    """The parts of the model's answer (thoughts, texts, functions to call), and if it was cut."""
    contents: Any = messages
    config = types.GenerateContentConfig(**settings)
    response = await answered(
        model.client.models.generate_content(model=model.name, contents=contents, config=config)
    )
    first = response.candidates[0] if response.candidates else None
    parts = (first.content.parts or []) if first and first.content else []
    reason: Any = first.finish_reason if first else None
    cut_off = reason == types.FinishReason.MAX_TOKENS
    if text_in(parts).strip() and str(getattr(reason, "value", reason)) in FILTERED:
        warn_of_half(model.name, "was ended by a safety filter")
    if not text_in(parts).strip() and not any(part.function_call for part in parts):
        if cut_off:
            raise StepFailed("The model reached its length limit before it wrote anything.")
        blocked = response.prompt_feedback.block_reason if response.prompt_feedback else None
        why = str(getattr(reason or blocked, "value", reason or blocked))
        if why not in {"None", "STOP", "FINISH_REASON_UNSPECIFIED", "BLOCKED_REASON_UNSPECIFIED"}:
            slip = why.startswith("MALFORMED")  # and not a decision
            raise StepFailed(f"The model gave no answer ({why}).", again=slip)
    return parts, cut_off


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
    "chat_for_json",
    "connect",
    "from_model",
    "from_person",
    "in_form",
    "parts_of_answer",
    "settings_for",
    "text_in",
]
