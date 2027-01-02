"""Replies with status 200 that no model wrote, and a wrong key that Gemini calls a bad request."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.base import ChatRequest, Message, ProviderError
from texoflow.providers.gemini import GeminiProvider
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.providers.openai_responses import OpenAIResponsesProvider

ADAPTERS = [OpenAICompatProvider, OpenAIResponsesProvider, AnthropicProvider, GeminiProvider]
PAGE = httpx2.Response(200, text="<html>Welcome</html>", headers={"content-type": "text/html"})


async def asked(adapter: Any, server: Server) -> ProviderError:
    provider = adapter(api_key="made-up-key", http_client=server.client())
    with pytest.raises(ProviderError) as caught:
        await provider.complete(ChatRequest(model="m", messages=(Message("user", "Hello"),)))
    return caught.value


@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_a_web_page(adapter: Any, server: Server) -> None:
    server.answer(PAGE)
    error = await asked(adapter, server)
    assert "not a model's answer" in str(error)
    assert "base_url" in str(error)


@pytest.mark.parametrize(
    ("adapter", "body"),
    [
        (OpenAICompatProvider, []),
        (OpenAICompatProvider, None),
        (OpenAICompatProvider, {"choices": [{"index": 0, "finish_reason": "stop"}]}),
        (OpenAIResponsesProvider, []),
        (OpenAIResponsesProvider, None),
        (OpenAIResponsesProvider, {"status": "completed"}),
        (OpenAIResponsesProvider, {"status": "completed", "output": "hi"}),
        (OpenAIResponsesProvider, {"status": "completed", "output": ["hi", {}]}),
        (AnthropicProvider, {"content": None}),
        (AnthropicProvider, []),
    ],
)
async def test_json_of_another_kind(adapter: Any, body: Any, server: Server) -> None:
    server.answer(httpx2.Response(200, json=body))
    assert "not a model's answer" in str(await asked(adapter, server))


async def test_a_wrong_gemini_key(server: Server) -> None:
    detail = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}
    body = {"code": 400, "message": "m", "status": "INVALID_ARGUMENT", "details": [detail]}
    server.answer(httpx2.Response(400, json={"error": body}))
    assert "refused the API key" in str(await asked(GeminiProvider, server))
