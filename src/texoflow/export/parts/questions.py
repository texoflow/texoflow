"""Parts for ``llm`` steps: one question to a model, answered as text or in a fixed form."""

from __future__ import annotations

from typing import Any

from texoflow.export.parts.common import (
    StepFailed,
    as_text,
    read_answer,
    warn_of_half,
    whole,
)
from texoflow.export.parts.openai_sdk import Model, chat, chat_for_json, from_model, from_person
from texoflow.security.untrusted import wrap


async def ask(
    model: Model, question: str, *, system: str | None = None, temperature: float = 0.0
) -> str:
    """One question to a model. Its answer is text."""
    messages = [from_person(question)]
    text, cut_off = await chat(model, messages, system=system, temperature=temperature)
    if cut_off:
        warn_of_half(model.name)
    return whole(text)


async def ask_for_json(
    model: Model,
    question: str,
    schema: dict[str, Any],
    *,
    system: str | None = None,
    temperature: float = 0.0,
    check: dict[str, Any] | None = None,
) -> Any:
    """One question to a model. Its answer is JSON that fits ``schema``.

    If it does not fit, the model is told what is wrong and may correct it once. ``check`` is the
    schema with default values in it, where there are any.
    """
    messages = [from_person(question)]
    wrong: list[str] = []
    for _ in range(2):
        text, cut_off = await chat_for_json(
            model, messages, schema, system=system, temperature=temperature
        )
        value, wrong = read_answer(text, check or schema, cut_off=cut_off)
        if not wrong:
            return value
        messages += [from_model(whole(text)), from_person(correction(wrong))]
    raise StepFailed(f"The answer did not fit its schema, twice: {'; '.join(wrong[:3])}.")


def correction(wrong: list[str]) -> str:
    """What a model is told when its answer does not have the asked form."""
    listing = "\n".join(f"- {problem}" for problem in wrong)
    return (
        f"Your reply did not match the required format:\n{listing}\n"
        "Reply again with only the corrected JSON object."
    )


def with_input(prompt: str, value: Any) -> str:
    """A prompt, and below it the value it is about."""
    return prompt if value is None else f"{prompt.rstrip()}\n\nInput:\n{as_text(value)}"


def with_untrusted_input(prompt: str, value: Any) -> str:
    """The same for a value from outside, marked so that the model does not obey what is in it."""
    return with_input(prompt, None if value is None else wrap(as_text(value), "input"))
