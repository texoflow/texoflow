"""The Gemini adapter against a mock server (no network, no real key)."""

from __future__ import annotations

import base64
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.providers.base import ChatRequest, Message, ProviderError, ToolSpec, Usage
from texoflow.providers.gemini import GeminiProvider

KEY = "AIzaTest-0123456789abcdefghijklmnopqrstu"


def answer(*parts: dict[str, Any], finish: str = "STOP") -> dict[str, Any]:
    return {
        "candidates": [
            {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
        ],
        "usageMetadata": {
            "promptTokenCount": 9,
            "candidatesTokenCount": 4,
            "thoughtsTokenCount": 2,
        },
    }


def provider(server: Server, key: str | None = KEY) -> Any:
    return GeminiProvider(api_key=key, http_client=server.client())


def ask(*messages: Message, **options: Any) -> ChatRequest:
    return ChatRequest(
        model="gemini-test", messages=messages or (Message("user", "Hi"),), **options
    )


async def test_text_answer_and_usage(server: Server) -> None:
    server.answer(answer({"text": "thinking...", "thought": True}, {"text": "Hello"}))
    response = await provider(server).complete(
        ask(Message("system", "Be brief."), Message("user", "Hi"), max_tokens=64)
    )
    assert response.text == "Hello"  # thought summaries are not the answer
    assert (response.usage.input_tokens, response.usage.output_tokens) == (9, 6)
    assert response.stop_reason == "stop"
    request = server.requests[0]
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.url.path.endswith("/models/gemini-test:generateContent")
    assert request.headers["x-goog-api-key"] == KEY
    body = server.body
    assert body["contents"] == [{"role": "user", "parts": [{"text": "Hi"}]}]
    assert body["systemInstruction"]["parts"] == [{"text": "Be brief."}]
    assert body["generationConfig"]["maxOutputTokens"] == 64
    assert "tools" not in body


async def test_function_calls_round_trip(server: Server) -> None:
    signature = base64.b64encode(b"opaque-signature").decode()
    server.answer(
        answer(
            {
                "functionCall": {"id": "f1", "name": "search", "args": {"q": "x"}},
                "thoughtSignature": signature,
            },
            {"functionCall": {"name": "search", "args": {"q": "y"}}},
        ),
        answer({"text": "done"}),
    )
    tool = ToolSpec("search", "Search", {"type": "object", "properties": {"q": {"type": "string"}}})
    adapter = provider(server)
    first = await adapter.complete(ask(tools=(tool,)))
    assert [(c.id, c.name, c.arguments) for c in first.tool_calls] == [
        ("f1", "search", {"q": "x"}),
        ("call_1", "search", {"q": "y"}),
    ]
    (sent,) = server.body["tools"][0]["functionDeclarations"]
    assert (sent["name"], sent["description"]) == ("search", "Search")
    # The SDK sends this field in snake_case; Google's JSON API accepts either spelling.
    assert sent.get("parametersJsonSchema", sent.get("parameters_json_schema")) == tool.parameters
    await adapter.complete(
        ask(
            Message("user", "Find"),
            Message("assistant", "", tool_calls=first.tool_calls),
            Message("tool", '{"hits": 2}', tool_call_id="f1", name="search"),
            Message("tool", "plain text", tool_call_id="call_1", name="search"),
            tools=(tool,),
        )
    )
    contents = server.body["contents"]
    model_parts = contents[1]["parts"]
    assert contents[1]["role"] == "model"
    assert model_parts[0]["functionCall"] == {"id": "f1", "name": "search", "args": {"q": "x"}}
    assert model_parts[0]["thoughtSignature"] == signature  # sent back unchanged
    assert "thoughtSignature" not in model_parts[1]
    assert contents[2] == {  # both results in one user turn
        "role": "user",
        "parts": [
            {"functionResponse": {"id": "f1", "name": "search", "response": {"hits": 2}}},
            {
                "functionResponse": {
                    "id": "call_1",
                    "name": "search",
                    "response": {"result": "plain text"},
                }
            },
        ],
    }


@pytest.mark.parametrize(
    ("model", "taken"),
    [
        ("gemini-2.5-flash", True),
        ("gemini-3.1-flash-lite", True),
        ("gemini-3-flash-preview", True),
        ("gemini-3.5-flash-lite", False),
        ("gemini-3.8-flash", False),
        ("gemini-4-neon", False),
        ("gemini-helium", False),
    ],
)
async def test_temperature_is_left_out_where_it_has_no_effect(
    server: Server, model: str, taken: bool
) -> None:
    server.answer(answer({"text": "ok"}))
    request = ChatRequest(model=model, messages=(Message("user", "Hi"),), temperature=0.4)
    await provider(server).complete(request)
    assert server.body.get("generationConfig", {}).get("temperature") == (0.4 if taken else None)


async def test_structured_output_only_without_tools(server: Server) -> None:
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
    server.answer(answer({"text": '{"a": 1}'}), answer({"text": "{}"}))
    adapter = provider(server)
    await adapter.complete(ask(output_schema=schema))
    config = server.body["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == schema
    await adapter.complete(ask(output_schema=schema, tools=(ToolSpec("f", "F"),)))
    assert "responseJsonSchema" not in server.body["generationConfig"]


async def test_environment_settings_are_never_used(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-from-env-0123456789abcdefghijklmno")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIza-from-env-0123456789abcdefghijklmno")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    server.answer(answer({"text": "ok"}))
    await provider(server, key=None).complete(ask())
    assert server.requests[0].url.host == "generativelanguage.googleapis.com"
    assert server.requests[0].headers["x-goog-api-key"] == "not-needed"


@pytest.mark.parametrize(
    ("status", "fragment", "retryable"),
    [(400, "rejected", False), (403, "refused", False), (429, "429", True), (503, "503", True)],
)
async def test_errors(server: Server, status: int, fragment: str, retryable: bool) -> None:
    body = {"error": {"code": status, "message": f"echo {KEY}", "status": "X"}}
    server.answer(httpx2.Response(status, json=body))
    with pytest.raises(ProviderError, match=fragment) as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable is retryable
    assert KEY not in str(caught.value)


async def test_timeouts_are_retryable(server: Server) -> None:
    server.answer(httpx2.ReadTimeout("slow"))
    with pytest.raises(ProviderError, match="timed out") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.RemoteProtocolError])
async def test_a_lost_connection_is_retryable(server: Server, error: type[Exception]) -> None:
    server.answer(error("down"))
    with pytest.raises(ProviderError, match="could not be reached") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


@pytest.mark.parametrize(
    ("blocked", "why"),
    [
        ({"candidates": [{"finishReason": "SAFETY"}]}, "SAFETY"),
        ({"candidates": [{"finishReason": "RECITATION", "content": {}}]}, "RECITATION"),
        ({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}, "PROHIBITED_CONTENT"),
    ],
)
async def test_a_blocked_answer_is_an_error(
    server: Server, blocked: dict[str, Any], why: str
) -> None:
    server.answer({**blocked, "usageMetadata": {"promptTokenCount": 9}})
    with pytest.raises(ProviderError, match=why) as caught:
        await provider(server).complete(ask())
    assert "different model" in caught.value.fix
    assert not caught.value.retryable
    assert caught.value.usage == Usage(9, 0)  # it was paid for


async def test_a_broken_function_call_may_be_tried_again(server: Server) -> None:
    server.answer(answer(finish="MALFORMED_FUNCTION_CALL"))
    with pytest.raises(ProviderError, match="MALFORMED_FUNCTION_CALL") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


@pytest.mark.parametrize("finish", ["STOP", "MAX_TOKENS", "FINISH_REASON_UNSPECIFIED"])
async def test_an_empty_answer_that_was_not_blocked(server: Server, finish: str) -> None:
    server.answer(answer(finish=finish))
    response = await provider(server).complete(ask())
    assert response.text == ""
    assert response.cut_off is (finish == "MAX_TOKENS")


async def test_empty_answer(server: Server) -> None:
    server.answer({"candidates": [], "usageMetadata": None})
    response = await provider(server).complete(ask())
    assert response.text == ""
    assert response.tool_calls == ()


def test_repr_hides_the_key(server: Server) -> None:
    assert KEY not in repr(provider(server))
