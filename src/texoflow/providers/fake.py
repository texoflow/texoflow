"""A provider for tests, demos and offline development: scripted, recorded or replayed.

- ``FakeProvider(["Hello", {"category": "bug"}])`` answers calls in order.
- ``FakeProvider(lambda request: ...)`` answers from a function.
- ``Recorder(real_provider, path)`` saves real responses; ``Replayer(path)`` plays them back,
  so tests are free and repeatable. Files are JSON; nothing is ever unpickled.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from texoflow.errors import RunError
from texoflow.providers.base import (
    ChatRequest,
    ChatResponse,
    Provider,
    ProviderError,
    ToolCall,
    Usage,
)
from texoflow.security.redact import redact_value
from texoflow.spec.yamlio import atomic_write

Scripted = ChatResponse | str | dict[str, Any] | list[Any] | BaseException
Script = Callable[[ChatRequest], Scripted]


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def to_response(item: Scripted, request: ChatRequest) -> ChatResponse:
    """Turn a scripted item into a response (dicts and lists become JSON text)."""
    if isinstance(item, BaseException):
        raise item
    if isinstance(item, ChatResponse):
        return item
    text = item if isinstance(item, str) else json.dumps(item)
    prompt = sum(_estimate_tokens(m.content) for m in request.messages)
    return ChatResponse(text=text, usage=Usage(prompt, _estimate_tokens(text)))


def tool_call(name: str, call_id: str = "call_1", **arguments: Any) -> ChatResponse:
    """A scripted response asking to call a tool."""
    return ChatResponse(
        tool_calls=(ToolCall(id=call_id, name=name, arguments=arguments),), stop_reason="tool_calls"
    )


class FakeProvider:
    """Answers from a list (in order) or a function. Every request is kept in ``calls``."""

    def __init__(
        self,
        script: Iterable[Scripted] | Script | None = None,
        *,
        cost_per_call: float = 0.0,
        delay_s: float = 0.0,
    ) -> None:
        self._fn: Script | None = script if callable(script) else None
        self._queue: list[Scripted] = [] if script is None or callable(script) else list(script)
        self.cost_per_call = cost_per_call
        self.delay_s = delay_s
        self.calls: list[ChatRequest] = []

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls.append(request)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self._fn is not None:
            item = self._fn(request)
        elif self._queue:
            item = self._queue.pop(0)
        else:
            raise ProviderError(
                f"The fake provider has no scripted response left (call {len(self.calls)}).",
                "Add more responses to FakeProvider([...]) or pass a function.",
            )
        response = to_response(item, request)
        if response.cost_usd is None:
            response = ChatResponse(
                text=response.text,
                tool_calls=response.tool_calls,
                usage=response.usage,
                cost_usd=self.cost_per_call,
                stop_reason=response.stop_reason,
            )
        return response


def request_key(request: ChatRequest) -> str:
    """A stable fingerprint of a request, used to match recordings."""
    data = json.dumps(asdict(request), sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _response_to_json(response: ChatResponse) -> dict[str, Any]:
    return asdict(response)


def _response_from_json(data: dict[str, Any]) -> ChatResponse:
    """One saved answer. What a file leaves out gets the usual value."""
    return ChatResponse(
        text=str(data.get("text", "")),
        tool_calls=tuple(
            ToolCall(
                id=str(c["id"]),
                name=str(c["name"]),
                arguments=dict(c.get("arguments", {})),
                provider_data={str(k): str(v) for k, v in c.get("provider_data", {}).items()},
            )
            for c in data.get("tool_calls", [])
        ),
        usage=Usage(
            int(data.get("usage", {}).get("input_tokens", 0)),
            int(data.get("usage", {}).get("output_tokens", 0)),
            int(data.get("usage", {}).get("cached_tokens", 0)),
            int(data.get("usage", {}).get("cache_write_tokens", 0)),
        ),
        cost_usd=data.get("cost_usd"),
        stop_reason=str(data.get("stop_reason", "stop")),
    )


def load_recording(path: Path) -> dict[str, ChatResponse]:
    """The answers in a recording; none if there is no such file yet."""
    if path.is_symlink():  # a recorder would write to wherever a cloned project points it
        raise RunError(
            f"{path.name} is a link, and recordings are not read or written through links.",
            "Use a normal file.",
            code="bad_recording",
        )
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {key: _response_from_json(value) for key, value in raw["responses"].items()}
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError):
        raise RunError(
            f"{path.name} is not a recording made by Texo Flow. It was not changed.",
            "Give another file name, like workflows/hello.recording.json.",
            code="bad_recording",
        ) from None


class Recorder:
    """Pass calls to a real provider and save every response to a JSON file."""

    def __init__(self, provider: Provider, path: Path) -> None:
        self.provider = provider
        self.path = Path(path)
        self._saved = load_recording(self.path)

    async def aclose(self) -> None:
        close = getattr(self.provider, "aclose", None)
        if close is not None:
            await close()

    async def complete(self, request: ChatRequest) -> ChatResponse:
        response = await self.provider.complete(request)
        # Read again first: several recorders (one per provider) may share one file.
        self._saved = {**load_recording(self.path), request_key(request): response}
        data = {
            "version": 1,
            # Recordings are often committed as fixtures: mask any secret a model repeated.
            "responses": {
                k: redact_value(_response_to_json(v)) for k, v in sorted(self._saved.items())
            },
        }
        atomic_write(self.path, json.dumps(data, indent=2) + "\n")
        return response


class Replayer:
    """Answer from a recording made by ``Recorder``; unknown requests fail clearly."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise RunError(
                f"There is no recording {self.path.as_posix()}.",
                "Check the path, or make one with: texo run <flow> --record <file>",
                code="no_recording",
            )
        self._saved = load_recording(self.path)
        self.calls: list[ChatRequest] = []

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls.append(request)
        key = request_key(request)
        if key not in self._saved:
            raise ProviderError(
                f"No recorded response for this request in {self.path.as_posix()}.",
                "The prompt, model or input changed since recording. Record again with a real "
                "provider, or use FakeProvider for this test.",
            )
        return self._saved[key]
