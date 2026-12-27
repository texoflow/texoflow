"""What an agent and an SDK say to each other about functions, whichever SDK it is."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from texoflow.export.parts.common import StepFailed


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
    cut_off: bool = False
    """Whether the text ended at the model's length limit."""


def half_call(name: str) -> StepFailed:
    """The error for a call that ends in the middle. Running it could do real harm."""
    message = f"The model's call of '{name}' was cut off at its length limit, so it was not run."
    return StepFailed(message, again=True)
