"""Every server that speaks OpenAI's Chat Completions (Ollama, vLLM, LM Studio, Groq...).

Uses the official ``openai`` SDK (``pip install 'texoflow[openai]'``) with ``base_url`` from
``texo.toml``. OpenAI itself is asked through its newer API, see ``openai_responses``, unless the
provider says ``api = "chat_completions"``.
"""

from __future__ import annotations

import json
from typing import Any

from texoflow.providers._openai_client import OpenAIClient
from texoflow.providers._openai_models import (
    TOOL_MODELS,
    takes_temperature,
    tool_effort,
    tools_refused,
)
from texoflow.providers._sdk import (
    not_an_answer,
    parse_arguments,
    provider_error,
    strict_compatible,
)
from texoflow.providers.base import (
    ChatRequest,
    ChatResponse,
    Message,
    ProviderError,
    ToolCall,
    Usage,
    cut_off_call,
)
from texoflow.providers.pricing import is_local
from texoflow.security.redact import redact


def _message(message: Message) -> dict[str, Any]:
    """One message as the Chat Completions API writes it."""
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


class OpenAICompatProvider(OpenAIClient):
    """Chat completions with tool calling and JSON-schema structured output."""

    def _arguments(self, request: ChatRequest) -> dict[str, Any]:
        """The request as the SDK takes it."""
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": [_message(m) for m in request.messages],
        }
        if takes_temperature(request.model):
            kwargs["temperature"] = request.temperature
        if request.max_tokens is not None:
            # OpenAI's reasoning models refuse max_tokens; older local servers know nothing else.
            limit = "max_completion_tokens" if self._is_openai else "max_tokens"
            kwargs[limit] = request.max_tokens
        if request.tools:
            effort = tool_effort(request.model) if self._is_openai else None
            if effort is not None:
                kwargs["reasoning_effort"] = effort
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

    def _no_tools(self, request: ChatRequest) -> bool:
        return self._is_openai and bool(request.tools) and tools_refused(request.model)

    async def complete(self, request: ChatRequest) -> ChatResponse:
        try:
            response = await self._client.chat.completions.create(**self._arguments(request))
        except self._errors as exc:
            if getattr(exc, "status_code", None) in {400, 404} and self._no_tools(request):
                raise ProviderError(
                    f"OpenAI's {request.model} takes no tools through Chat Completions, which is "
                    "what this provider is set to use.",
                    'Remove api = "chat_completions" from the provider in texo.toml, or use '
                    f"{TOOL_MODELS} for an agent with tools or delegates.",
                ) from None
            raise provider_error(exc, self.name, local=is_local(self.base_url)) from None
        from openai.types.chat import ChatCompletion  # noqa: PLC0415 - an optional extra

        if not isinstance(response, ChatCompletion):
            raise not_an_answer(self.name)
        raw = response.usage
        parts = getattr(raw, "prompt_tokens_details", None)
        usage = (
            Usage(
                raw.prompt_tokens,
                raw.completion_tokens,
                # Many servers that speak this API say nothing about a cache.
                cached_tokens=getattr(parts, "cached_tokens", None) or 0,
                cache_write_tokens=getattr(parts, "cache_write_tokens", None) or 0,
            )
            if raw
            else Usage()
        )
        try:
            return self._read(response, usage)
        except ProviderError as error:
            error.usage = usage  # the call was paid for even though its answer is unusable
            raise

    def _read(self, response: Any, usage: Usage) -> ChatResponse:
        """The answer, or an error if there is none that can be used."""
        if not response.choices:
            raise ProviderError(f"{self.name} returned no answer.", "Try again.", retryable=True)
        choice = response.choices[0]
        message = choice.message
        if message is None:
            raise not_an_answer(self.name)
        refusal = getattr(message, "refusal", None)
        if refusal and not message.content and not message.tool_calls:
            raise ProviderError(
                f"The model declined to answer: {redact(str(refusal))[:200]}",
                "Rephrase the task, or use a different model.",
            )
        if choice.finish_reason == "content_filter" and not (message.content or message.tool_calls):
            raise ProviderError(
                f"{self.name} held the answer back (its content filter).",
                "Rephrase the task, or use a different model.",
            )
        wanted = [
            call
            for call in message.tool_calls or []
            if getattr(call, "type", "function") == "function"
        ]
        if choice.finish_reason == "length" and wanted:
            raise cut_off_call(wanted[-1].function.name)  # before its half JSON is read
        calls = tuple(
            ToolCall(
                id=call.id,
                name=call.function.name,
                arguments=parse_arguments(call.function.arguments, call.function.name),
            )
            for call in wanted
        )
        return ChatResponse(
            text=message.content or "",
            tool_calls=calls,
            usage=usage,
            stop_reason=choice.finish_reason or "stop",
        )
