"""One interface for every model provider.

Adapters (OpenAI-compatible, Anthropic, Gemini, the fake) turn a ``ChatRequest`` into the
provider's own API call and give back a ``ChatResponse``. The runtime never sees SDK types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from texoflow.errors import RunError

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call; ``parameters`` is a JSON Schema object."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=lambda: {"type": "object"})


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    provider_data: dict[str, str] = field(default_factory=dict)
    """Opaque values a provider needs back on the next turn (Gemini's thought signatures)."""


@dataclass(frozen=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class ChatRequest:
    model: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    output_schema: dict[str, Any] | None = None
    """JSON Schema the reply must follow (structured output), if any."""
    temperature: float = 0.0
    max_tokens: int | None = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class ChatResponse:
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()
    cost_usd: float | None = None
    """Set by adapters that know the price; otherwise the runtime prices it from models.toml."""
    stop_reason: str = "stop"


@runtime_checkable
class Provider(Protocol):
    """Anything that can answer a chat request."""

    async def complete(self, request: ChatRequest) -> ChatResponse: ...


class ProviderError(RunError):
    """A provider call failed. ``retryable`` errors (timeouts, rate limits, 5xx) are retried."""

    usage: Usage | None = None
    """Tokens billed for a call that answered but could not be used (charged to the budget)."""

    def __init__(
        self, message: str, fix: str = "", *, retryable: bool = False, code: str = "provider"
    ) -> None:
        super().__init__(message, fix, code=code, retryable=retryable)
