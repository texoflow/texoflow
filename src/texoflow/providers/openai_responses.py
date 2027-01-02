"""OpenAI's own models, through its Responses API.

Its strongest models take tools only here. Nothing is kept at OpenAI (``store: false``), so the
model's reasoning comes back encrypted, and goes out again with the results of its tool calls.
Servers that only speak like OpenAI are asked through Chat Completions, see ``openai_compat``.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from texoflow.providers._openai_client import OpenAIClient
from texoflow.providers._openai_models import can_reason, takes_temperature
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
from texoflow.security.redact import redact

ITEMS = "openai_items"
"""provider_data key: everything the model gave in the turn, sent back unchanged and in order."""
MODEL = "openai_model"
"""provider_data key: the model that gave it. Another one cannot read its reasoning."""
SMALLEST_LIMIT = 16
"""OpenAI refuses a lower ``max_output_tokens``."""
_TRY_AGAIN = frozenset({"server_error", "rate_limit_exceeded"})
_CODE = re.compile(r"[a-z_]{1,40}")


def _items(message: Message, model: str) -> list[dict[str, Any]]:
    """One message as the Responses API writes it."""
    if message.role == "tool":
        return [
            {
                "type": "function_call_output",
                "call_id": message.tool_call_id or "",
                "output": message.content,
            }
        ]
    if message.role != "assistant":
        return [{"role": message.role, "content": message.content}]
    if message.tool_calls:
        kept = message.tool_calls[0].provider_data
        if kept.get(MODEL) == model and ITEMS in kept:
            items: list[dict[str, Any]] = json.loads(kept[ITEMS])
            return items
    # An empty reply, before a request to repair it, is left out.
    text = [{"role": "assistant", "content": message.content}] if message.content else []
    return text + [
        {
            "type": "function_call",
            "call_id": call.id,
            "name": call.name,
            "arguments": json.dumps(call.arguments),
        }
        for call in message.tool_calls
    ]


class OpenAIResponsesProvider(OpenAIClient):
    """Responses with tool calling, reasoning between the calls and structured output."""

    longest_answer = 32_000
    """The limit of an answer if the step sets none, reasoning included. OpenAI advises to leave
    at least 25,000 tokens for both. The same number is set aside in the budget."""

    def _arguments(self, request: ChatRequest) -> dict[str, Any]:
        """The request as the SDK takes it."""
        model = request.model
        kwargs: dict[str, Any] = {
            "model": model,
            "input": [item for message in request.messages for item in _items(message, model)],
            "store": False,
        }
        if takes_temperature(model):
            kwargs["temperature"] = request.temperature
        if request.max_tokens is not None:
            kwargs["max_output_tokens"] = max(request.max_tokens, SMALLEST_LIMIT)
        elif can_reason(model):  # older models have lower limits of their own
            kwargs["max_output_tokens"] = self.longest_answer
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    # Left out, OpenAI would rewrite the schema and make every argument required.
                    "strict": False,
                }
                for tool in request.tools
            ]
        if request.output_schema is not None:
            kwargs["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "output",
                    "schema": request.output_schema,
                    "strict": strict_compatible(request.output_schema),
                }
            }
        return kwargs

    async def complete(self, request: ChatRequest) -> ChatResponse:
        try:
            response = await self._client.responses.create(**self._arguments(request))
        except self._errors as exc:
            raise provider_error(exc, self.name) from None
        items = getattr(response, "output", None)
        if not isinstance(items, list) or not all(hasattr(item, "type") for item in items):
            raise not_an_answer(self.name)
        raw = getattr(response, "usage", None)
        parts = getattr(raw, "input_tokens_details", None)
        usage = (
            Usage(
                raw.input_tokens,
                raw.output_tokens,
                cached_tokens=getattr(parts, "cached_tokens", None) or 0,
                cache_write_tokens=getattr(parts, "cache_write_tokens", None) or 0,
            )
            if raw
            else Usage()
        )
        try:
            return self._read(response, request.model, usage)
        except ProviderError as error:
            error.usage = usage  # the call was paid for even though its answer is unusable
            raise

    def _read(self, response: Any, model: str, usage: Usage) -> ChatResponse:
        """The answer, or an error if there is none that can be used."""
        if response.status not in {"completed", "incomplete", None}:  # usually "failed"
            raise self._failed(response)
        text, refusal = _said(response.output)
        wanted = [item for item in response.output if item.type == "function_call"]
        stopped = None
        if response.status == "incomplete":
            reason = getattr(response.incomplete_details, "reason", None)
            # Whatever else ends an answer early leaves half of it, like the length limit does.
            stopped = "content_filter" if reason == "content_filter" else "length"
        if not text and not wanted:
            if refusal:
                raise ProviderError(
                    f"The model declined to answer: {redact(refusal)[:200]}",
                    "Rephrase the task, or use a different model.",
                )
            if stopped == "content_filter":
                raise ProviderError(
                    f"{self.name} held the answer back (its content filter).",
                    "Rephrase the task, or use a different model.",
                )
        if stopped and wanted:
            raise cut_off_call(wanted[-1].name)  # before its half JSON is read
        calls = [
            ToolCall(
                id=item.call_id,
                name=item.name,
                arguments=parse_arguments(item.arguments, item.name),
            )
            for item in wanted
        ]
        if calls:
            items = [item.to_dict(mode="json", warnings=False) for item in response.output]
            calls[0] = replace(calls[0], provider_data={ITEMS: json.dumps(items), MODEL: model})
        return ChatResponse(
            text=text,
            tool_calls=tuple(calls),
            usage=usage,
            stop_reason=stopped or ("tool_calls" if calls else "stop"),
        )

    def _failed(self, response: Any) -> ProviderError:
        """OpenAI answers "all is well" and then says in the answer that it is not."""
        code = str(getattr(response.error, "code", None) or response.status)
        why = f" ({code})" if _CODE.fullmatch(code) else ""
        again = code in _TRY_AGAIN
        return ProviderError(
            f"{self.name} could not finish the answer{why}.",
            "Try again later, or give the step a retry setting."
            if again
            else "Rephrase the task, or use a different model.",
            retryable=again,
        )


def _said(output: list[Any]) -> tuple[str, str]:
    """What the model wrote, and why it declined if it did.

    What it says on the way to its answer ("I will look that up") is left out, unless there is
    nothing else.
    """
    answer: list[str] = []
    on_the_way: list[str] = []
    refusal = ""
    for item in output:
        if item.type != "message":
            continue
        for part in item.content or []:
            if part.type == "output_text":
                phase = getattr(item, "phase", None)
                (on_the_way if phase == "commentary" else answer).append(part.text)
            elif part.type == "refusal":
                refusal = part.refusal
    return "".join(answer) or "".join(on_the_way), refusal


__all__ = ["OpenAIResponsesProvider"]
