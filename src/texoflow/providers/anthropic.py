"""Anthropic's Claude models, through the official ``anthropic`` SDK.

``pip install 'texoflow[anthropic]'``. Tool calls map to ``tool_use`` blocks, tool results to
``tool_result`` blocks, and structured output to ``output_config`` with a JSON schema.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from texoflow.providers._sdk import (
    DEFAULT_URLS,
    NO_KEY,
    OwnsClient,
    missing_extra,
    not_an_answer,
    provider_error,
    refuse_env_headers,
    safe_client,
)
from texoflow.providers.base import (
    ChatRequest,
    ChatResponse,
    Message,
    ProviderError,
    ToolCall,
    Usage,
)

DEFAULT_URL = DEFAULT_URLS["anthropic"]
MAX_TOKENS = 16_000  # a generous ceiling for non-streaming calls; truncation costs a retry
BLOCKS = "anthropic_content"
"""provider_data key: the assistant turn's content blocks (thinking included), sent back as-is."""


def _messages(messages: tuple[Message, ...]) -> tuple[str, list[dict[str, Any]]]:
    """(system text, conversation) in Anthropic's shape: tool results ride in user turns."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            continue
        if message.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id or "",
                "content": message.content,
            }
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if message.role == "assistant" and not message.content and not message.tool_calls:
            continue  # an empty reply, before a repair request: the API refuses empty text
        if message.role == "assistant" and message.tool_calls:
            saved = message.tool_calls[0].provider_data.get(BLOCKS)
            if saved:  # thinking blocks must go back unchanged, in their original order
                out.append({"role": "assistant", "content": json.loads(saved)})
                continue
            blocks: list[dict[str, Any]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            blocks += [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                for c in message.tool_calls
            ]
            out.append({"role": "assistant", "content": blocks})
            continue
        out.append({"role": message.role, "content": message.content})
    return system, out


def _enforceable(schema: dict[str, Any]) -> bool:
    """Whether every object lists its properties, which Anthropic needs to enforce a schema.

    Objects there may not have extra properties, so one that lists none would always be empty.
    Such a schema goes in the prompt instead; Texo Flow checks every reply either way.
    """
    if schema.get("type") == "object" and "properties" not in schema:
        return False
    items = schema.get("items")
    inside = [*schema.get("properties", {}).values(), *([items] if isinstance(items, dict) else [])]
    return all(map(_enforceable, inside))


def _usage(raw: Any) -> Usage:
    """Anthropic counts what was cached beside ``input_tokens``, not in it."""
    read = raw.cache_read_input_tokens or 0
    written = raw.cache_creation_input_tokens or 0
    return Usage(raw.input_tokens + read + written, raw.output_tokens, read, written)


class AnthropicProvider(OwnsClient):
    """Messages API with tool use and JSON-schema structured output."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        name: str = "anthropic",
        http_client: Any = None,
    ) -> None:
        try:
            import anthropic  # noqa: PLC0415 - an optional extra, imported only when used
        except ImportError:
            raise missing_extra("anthropic", "anthropic", "anthropic") from None
        refuse_env_headers("ANTHROPIC_CUSTOM_HEADERS", name)
        self.name = name
        self.base_url = base_url
        home = urlsplit(DEFAULT_URL).hostname
        self._is_anthropic = not base_url or urlsplit(base_url).hostname == home
        self._errors: tuple[type[Exception], ...] = (anthropic.AnthropicError,)
        self._owned = None if http_client else safe_client(timeout_s)
        self._client = anthropic.AsyncAnthropic(
            # Both explicit: the SDK would otherwise read ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL.
            api_key=api_key or NO_KEY,
            base_url=base_url or DEFAULT_URL,
            timeout=timeout_s,
            max_retries=0,
            http_client=http_client or self._owned,
        )

    def __repr__(self) -> str:  # never shows the key
        return f"AnthropicProvider(name={self.name!r}, base_url={self.base_url!r})"

    def _arguments(self, request: ChatRequest) -> dict[str, Any]:
        """The request as the SDK takes it. A schema it cannot enforce goes into the prompt."""
        system, messages = _messages(request.messages)
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            # No temperature: current Claude models reject sampling parameters.
            "max_tokens": request.max_tokens or MAX_TOKENS,
        }
        schema = request.output_schema
        if schema is not None and not _enforceable(schema):
            system += (
                "\n\nReply with only a JSON object that matches this JSON Schema:\n"
                + json.dumps(schema, ensure_ascii=False)
            )
        elif schema is not None:
            kwargs["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        if system:
            kwargs["system"] = system.lstrip()
        if request.tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in request.tools
            ]
            if self._is_anthropic:  # a gateway may refuse the field
                # An agent sends its whole conversation again with each tool result. Read from the
                # cache it costs a tenth; the first time it costs a quarter more.
                kwargs["cache_control"] = {"type": "ephemeral"}
        return kwargs

    async def complete(self, request: ChatRequest) -> ChatResponse:
        try:
            response = await self._client.messages.create(**self._arguments(request))
        except self._errors as exc:
            raise provider_error(exc, self.name) from None
        if not isinstance(getattr(response, "content", None), list):
            raise not_an_answer(self.name)
        raw = response.usage
        usage = _usage(raw) if raw else Usage()
        if response.stop_reason == "refusal":
            error = ProviderError(
                "The model declined this request.",
                "Rephrase the task, or use a different model.",
            )
            error.usage = usage
            raise error
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            kind = getattr(block, "type", "")
            if kind == "text":
                texts.append(block.text)
            elif kind == "tool_use":
                arguments = block.input if isinstance(block.input, dict) else {}
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(arguments)))
        if calls:
            if response.stop_reason == "schema_enforcement_failed":
                failed = ProviderError(
                    f"The model's call of '{calls[-1].name}' did not fit its schema, so it was "
                    "not run.",
                    "Try again, or use a different model.",
                    retryable=True,
                )
                failed.usage = usage
                raise failed
            content = [b.model_dump(mode="json", exclude_none=True) for b in response.content]
            calls[0] = replace(calls[0], provider_data={BLOCKS: json.dumps(content)})
        return ChatResponse(
            text="".join(texts),
            tool_calls=tuple(calls),
            usage=usage,
            stop_reason=str(response.stop_reason or "stop"),
        )
