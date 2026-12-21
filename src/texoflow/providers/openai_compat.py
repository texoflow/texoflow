"""OpenAI and every OpenAI-compatible server (Ollama, vLLM, LM Studio, Groq, OpenRouter...).

Uses the official ``openai`` SDK (``pip install 'texoflow[openai]'``) with ``base_url`` from
``texo.toml``. Retries are left to Texo Flow's executor, so the SDK's own are turned off.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from texoflow.providers._sdk import (
    DEFAULT_URLS,
    NO_KEY,
    OwnsClient,
    missing_extra,
    parse_arguments,
    provider_error,
    refuse_env_headers,
    safe_client,
    strict_compatible,
)
from texoflow.providers.base import (
    ChatRequest,
    ChatResponse,
    Message,
    ProviderError,
    ToolCall,
    Usage,
)
from texoflow.providers.pricing import is_local
from texoflow.security.redact import redact

DEFAULT_URL = DEFAULT_URLS["openai_compat"]


def _message(message: Message) -> dict[str, Any]:
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id or "",
            "content": message.content,
        }
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                for call in message.tool_calls
            ],
        }
    return {"role": message.role, "content": message.content}


class OpenAICompatProvider(OwnsClient):
    """Chat completions with tool calling and JSON-schema structured output."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        name: str = "openai",
        http_client: Any = None,
    ) -> None:
        try:
            import openai  # noqa: PLC0415 - an optional extra, imported only when used
        except ImportError:
            raise missing_extra("openai_compat", "openai", "openai") from None
        self.name = name
        self.base_url = base_url
        self._errors: tuple[type[Exception], ...] = (openai.OpenAIError,)
        refuse_env_headers("OPENAI_CUSTOM_HEADERS", name)
        address = base_url or DEFAULT_URL  # explicit, so OPENAI_BASE_URL is never used
        # OPENAI_ORG_ID / OPENAI_PROJECT_ID are read by the SDK; only OpenAI itself gets them.
        foreign = urlsplit(address).hostname != urlsplit(DEFAULT_URL).hostname
        self._owned = (
            None
            if http_client
            else safe_client(
                timeout_s,
                strip_headers=("openai-organization", "openai-project") if foreign else (),
            )
        )
        self._client = openai.AsyncOpenAI(
            api_key=api_key or NO_KEY,
            base_url=address,
            timeout=timeout_s,
            max_retries=0,
            http_client=http_client or self._owned,
        )

    def __repr__(self) -> str:  # never shows the key
        return f"OpenAICompatProvider(name={self.name!r}, base_url={self.base_url!r})"

    def _arguments(self, request: ChatRequest) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": [_message(m) for m in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in request.tools
            ]
        if request.output_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "output",
                    "schema": request.output_schema,
                    "strict": strict_compatible(request.output_schema),
                },
            }
        return kwargs

    async def complete(self, request: ChatRequest) -> ChatResponse:
        try:
            response = await self._client.chat.completions.create(**self._arguments(request))
        except self._errors as exc:
            raise provider_error(exc, self.name, local=is_local(self.base_url)) from None
        raw = response.usage
        usage = Usage(raw.prompt_tokens, raw.completion_tokens) if raw else Usage()
        try:
            return self._read(response, usage)
        except ProviderError as error:
            error.usage = usage  # the call was paid for even though its answer is unusable
            raise

    def _read(self, response: Any, usage: Usage) -> ChatResponse:
        if not response.choices:
            raise ProviderError(f"{self.name} returned no answer.", "Try again.", retryable=True)
        choice = response.choices[0]
        message = choice.message
        refusal = getattr(message, "refusal", None)
        if refusal and not message.content and not message.tool_calls:
            raise ProviderError(
                f"The model declined to answer: {redact(str(refusal))[:200]}",
                "Rephrase the task, or use a different model.",
            )
        calls = tuple(
            ToolCall(
                id=call.id,
                name=call.function.name,
                arguments=parse_arguments(call.function.arguments, call.function.name),
            )
            for call in message.tool_calls or []
            if getattr(call, "type", "function") == "function"
        )
        return ChatResponse(
            text=message.content or "",
            tool_calls=calls,
            usage=usage,
            stop_reason=choice.finish_reason or "stop",
        )
