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
    """The model asks to run a tool. ``id`` ties the tool's result to this request."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    provider_data: dict[str, str] = field(default_factory=dict)
    """Opaque values a provider needs back on the next turn (Gemini's thought signatures)."""


@dataclass(frozen=True)
class Message:
    """One turn of a conversation. A ``tool`` message answers the call ``tool_call_id``."""

    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class ChatRequest:
    """Everything a model is asked in one call."""

    model: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    output_schema: dict[str, Any] | None = None
    """JSON Schema the reply must follow (structured output), if any."""
    temperature: float = 0.0
    max_tokens: int | None = None
    """The longest answer to pay for; None leaves it to the adapter or the provider."""


@dataclass(frozen=True)
class Usage:
    """What a call used. Zero for both counts means that the provider did not say."""

    input_tokens: int = 0
    """The whole prompt, with what came from the provider's cache or was written to it."""
    output_tokens: int = 0
    cached_tokens: int = 0
    """The part of the input that was read from the cache, which costs less."""
    cache_write_tokens: int = 0
    """The part of the input that was written to the cache, which costs more."""


@dataclass(frozen=True)
class ChatResponse:
    """A model's answer: text, or tools it wants to use first."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()
    cost_usd: float | None = None
    """Set by adapters that know the price; otherwise the runtime prices it from models.toml."""
    stop_reason: str = "stop"

    @property
    def cut_off(self) -> bool:
        """The answer ends early: it reached the length limit of the model or of its context."""
        return self.stop_reason in _CUT_OFF

    @property
    def filtered(self) -> bool:
        """The provider's safety filter ended the answer early."""
        return self.stop_reason in _FILTERED


_CUT_OFF = frozenset({"length", "max_tokens", "model_context_window_exceeded"})
"""What OpenAI and the servers that speak its API, Anthropic and Gemini call it."""
_FILTERED = frozenset(
    {"content_filter", "safety", "recitation", "blocklist", "prohibited_content", "spii"}
)
"""The same for a safety filter: OpenAI's word, then Gemini's. Anthropic declines as a whole."""


@runtime_checkable
class Provider(Protocol):
    """Anything that can answer a chat request."""

    async def complete(self, request: ChatRequest) -> ChatResponse:
        """Answer ``request``, or raise ``ProviderError``. Called side by side for parallel steps.

        Leave retries and budgets to the runtime, and never put a key into an error.
        """
        ...


class ProviderError(RunError):
    """A provider call failed. ``retryable`` errors (timeouts, rate limits, 5xx) are retried."""

    usage: Usage | None = None
    """Tokens billed for a call that answered but could not be used (charged to the budget)."""

    def __init__(
        self, message: str, fix: str = "", *, retryable: bool = False, code: str = "provider"
    ) -> None:
        super().__init__(message, fix, code=code, retryable=retryable)


def cut_off_call(tool: str) -> ProviderError:
    """The error for a tool call with half its arguments: running it could do real harm."""
    return ProviderError(
        f"The model's call of '{tool}' was cut off at its length limit, so it was not run.",
        "Have it write less in one call, for example one part at a time, or use a model that "
        "allows longer answers.",
        retryable=True,
        code="cut_off",
    )
