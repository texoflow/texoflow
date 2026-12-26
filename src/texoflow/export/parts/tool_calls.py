"""What an agent and an SDK say to each other about functions, whichever SDK it is."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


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
