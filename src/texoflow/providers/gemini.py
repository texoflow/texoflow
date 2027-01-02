"""Google's Gemini models, through the official ``google-genai`` SDK.

``pip install 'texoflow[gemini]'``. Automatic function calling is turned off: Texo Flow's agent
loop decides which tools run. Gemini cannot combine tools with a response schema on every model,
so a schema is only sent when no tools are offered (the agent loop asks for JSON and repairs).
"""

from __future__ import annotations

import base64
import importlib
import json
import re
from typing import Any

from texoflow.providers._sdk import (
    DEFAULT_URLS,
    NO_KEY,
    OwnsClient,
    missing_extra,
    not_an_answer,
    provider_error,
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

SIGNATURE = "thought_signature"
_NOT_BLOCKED = {"STOP", "MAX_TOKENS", "FINISH_REASON_UNSPECIFIED", "BLOCKED_REASON_UNSPECIFIED"}
_IGNORES_TEMPERATURE = re.compile(r"gemini-(?:3\.[5-9]|[4-9]|\d\d|[a-z])")
"""Gemini 3.5 and later: a temperature has no effect, and Google says new models may refuse it."""
DEFAULT_URL = DEFAULT_URLS["gemini"]


def ignores_temperature(model: str) -> bool:
    """Whether requests to this model leave the temperature out."""
    return _IGNORES_TEMPERATURE.match(model) is not None


_PAID_CACHE = re.compile(r"(?:models/)?gemini-(?:4|helium)(?![\d.])")
"""Models whose cache costs money to fill: the Gemini 4 family, from 12 January 2027."""
CACHE_FROM = 4_096
"""Google does not cache shorter prompts."""


def _usage(meta: Any, model: str) -> Usage:
    """Google says what it read from its cache, but not what it wrote to it. Where that costs
    money, all the rest of a prompt long enough to be cached is taken as written."""
    total = meta.prompt_token_count or 0
    read = meta.cached_content_token_count or 0
    paid = total >= CACHE_FROM and _PAID_CACHE.match(model)
    return Usage(
        total,
        (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0),
        cached_tokens=read,
        cache_write_tokens=max(total - read, 0) if paid else 0,
    )


class GeminiProvider(OwnsClient):
    """generate_content with function declarations and JSON-schema output."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        name: str = "gemini",
        http_client: Any = None,
    ) -> None:
        try:
            from google import genai  # noqa: PLC0415 - an optional extra, imported only when used
            from google.genai import errors, types  # noqa: PLC0415
        except ImportError:
            raise missing_extra("gemini", "gemini", "google-genai") from None
        self.name = name
        self.base_url = base_url
        self._types = types
        self._errors: tuple[type[Exception], ...] = (errors.APIError, *_transport_errors())
        self._owned = None if http_client else safe_client(timeout_s)
        options = types.HttpOptions(
            base_url=base_url or DEFAULT_URL,
            timeout=int(timeout_s * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
            # Always ours: without it the SDK may use aiohttp, which reads proxy settings.
            httpx_async_client=http_client or self._owned,
        )
        # All explicit: the SDK would otherwise read GEMINI_API_KEY, GOOGLE_API_KEY and
        # GOOGLE_GENAI_USE_VERTEXAI (switching to Google Cloud credentials).
        self._client = genai.Client(vertexai=False, api_key=api_key or NO_KEY, http_options=options)

    def __repr__(self) -> str:  # never shows the key
        return f"GeminiProvider(name={self.name!r}, base_url={self.base_url!r})"

    def _contents(self, messages: tuple[Message, ...]) -> list[Any]:
        """The conversation without system messages; results of tools are put together."""
        types = self._types
        contents: list[Any] = []
        for message in messages:
            if message.role == "system":
                continue
            if message.role == "tool":
                try:
                    result = json.loads(message.content)
                except json.JSONDecodeError:
                    result = message.content
                part = types.Part(
                    function_response=types.FunctionResponse(
                        id=message.tool_call_id,
                        name=message.name or "",
                        response=result if isinstance(result, dict) else {"result": result},
                    )
                )
                if (
                    contents
                    and contents[-1].role == "user"
                    and contents[-1].parts[-1].function_response
                ):
                    contents[-1].parts.append(part)
                else:
                    contents.append(types.Content(role="user", parts=[part]))
                continue
            role = "model" if message.role == "assistant" else "user"
            parts = [types.Part(text=message.content)] if message.content else []
            for call in message.tool_calls:
                signature = call.provider_data.get(SIGNATURE)
                parts.append(
                    types.Part(
                        function_call=types.FunctionCall(
                            id=call.id, name=call.name, args=call.arguments
                        ),
                        thought_signature=base64.b64decode(signature) if signature else None,
                    )
                )
            contents.append(types.Content(role=role, parts=parts or [types.Part(text="")]))
        return contents

    def _config(self, request: ChatRequest) -> Any:
        """What the request holds besides the conversation: instructions, schema and tools."""
        types = self._types
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        config: dict[str, Any] = {
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if not ignores_temperature(request.model):
            config["temperature"] = request.temperature
        if system:
            config["system_instruction"] = system
        if request.max_tokens is not None:
            config["max_output_tokens"] = request.max_tokens
        if request.tools:
            config["tools"] = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name,
                            description=t.description,
                            parameters_json_schema=t.parameters,
                        )
                        for t in request.tools
                    ]
                )
            ]
        elif request.output_schema is not None:
            config["response_mime_type"] = "application/json"
            config["response_json_schema"] = request.output_schema
        return types.GenerateContentConfig(**config)

    def _check_blocked(self, reason: Any, usage: Usage) -> None:
        """Raise when Gemini gave a reason for its empty answer, other than being done."""
        why = str(getattr(reason, "value", reason) or "STOP")
        if why in _NOT_BLOCKED:
            return
        error = ProviderError(
            f"{self.name} gave no answer ({why}).",
            "Rephrase the task, or use a different model.",
            retryable=why.startswith("MALFORMED"),  # the model's slip, not a decision
        )
        error.usage = usage
        raise error

    async def complete(self, request: ChatRequest) -> ChatResponse:
        try:
            response = await self._client.aio.models.generate_content(
                model=request.model,
                contents=self._contents(request.messages),
                config=self._config(request),
            )
        except self._errors as exc:
            raise provider_error(exc, self.name) from None
        except json.JSONDecodeError:
            raise not_an_answer(self.name) from None
        texts: list[str] = []
        calls: list[ToolCall] = []
        candidates = response.candidates or []
        parts = (candidates[0].content.parts or []) if candidates and candidates[0].content else []
        for index, part in enumerate(parts):
            if part.function_call is not None:
                data = {}
                if part.thought_signature:
                    data[SIGNATURE] = base64.b64encode(part.thought_signature).decode("ascii")
                calls.append(
                    ToolCall(
                        id=part.function_call.id or f"call_{index}",
                        name=part.function_call.name or "",
                        arguments=dict(part.function_call.args or {}),
                        provider_data=data,
                    )
                )
            elif part.text and not part.thought:
                texts.append(part.text)
        meta = response.usage_metadata
        usage = _usage(meta, request.model) if meta else Usage()
        reason = candidates[0].finish_reason if candidates else None
        if not texts and not calls:
            feedback = response.prompt_feedback
            self._check_blocked(reason or (feedback and feedback.block_reason), usage)
        return ChatResponse(
            text="".join(texts),
            tool_calls=tuple(calls),
            usage=usage,
            stop_reason=str(getattr(reason, "value", reason) or "stop").lower(),
        )


def _transport_errors() -> tuple[type[Exception], ...]:
    found: list[type[Exception]] = []
    for module in ("httpx2", "httpx"):
        try:
            imported = importlib.import_module(module)
        except ImportError:  # pragma: no cover - google-genai always brings one
            continue
        found.append(imported.HTTPError)
    return tuple(found)
