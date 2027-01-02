"""The Anthropic adapter against a mock server (no network, no real key)."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.base import ChatRequest, Message, ProviderError, ToolCall, ToolSpec

KEY = "sk-ant-test-0123456789abcdefgh"


def message(*content: dict[str, Any], stop: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": list(content),
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 20, "output_tokens": 5},
    }


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def provider(server: Server, key: str | None = KEY, base_url: str | None = None) -> Any:
    return AnthropicProvider(api_key=key, base_url=base_url, http_client=server.client())


def ask(*messages: Message, **options: Any) -> ChatRequest:
    return ChatRequest(
        model="claude-test", messages=messages or (Message("user", "Hi"),), **options
    )


async def test_text_answer_system_and_defaults(server: Server) -> None:
    server.answer(message(text("Hello"), text(" there")))
    response = await provider(server).complete(
        ask(Message("system", "Be brief."), Message("system", "Be kind."), Message("user", "Hi"))
    )
    assert response.text == "Hello there"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (20, 5)
    assert response.stop_reason == "end_turn"
    request = server.requests[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = server.body
    assert body["system"] == "Be brief.\n\nBe kind."
    assert body["messages"] == [{"role": "user", "content": "Hi"}]
    assert body["max_tokens"] == 16_000
    assert "temperature" not in body  # current Claude models reject sampling parameters
    assert "tools" not in body
    assert "output_config" not in body


async def test_tool_use_round_trip(server: Server) -> None:
    server.answer(
        message(
            text("Let me look."),
            {"type": "tool_use", "id": "tu1", "name": "search", "input": {"q": "x"}},
            {"type": "tool_use", "id": "tu2", "name": "search", "input": {"q": "y"}},
            stop="tool_use",
        ),
        message(text("done")),
    )
    tool = ToolSpec("search", "Search", {"type": "object", "properties": {"q": {"type": "string"}}})
    adapter = provider(server)
    first = await adapter.complete(ask(tools=(tool,), max_tokens=100))
    assert first.text == "Let me look."
    assert [(c.id, c.name, c.arguments) for c in first.tool_calls] == [
        ("tu1", "search", {"q": "x"}),
        ("tu2", "search", {"q": "y"}),
    ]
    assert server.body["tools"] == [
        {"name": "search", "description": "Search", "input_schema": tool.parameters}
    ]
    assert server.body["max_tokens"] == 100
    await adapter.complete(
        ask(
            Message("user", "Find"),
            Message("assistant", first.text, tool_calls=first.tool_calls),
            Message("tool", "r1", tool_call_id="tu1", name="search"),
            Message("tool", "r2", tool_call_id="tu2", name="search"),
            tools=(tool,),
        )
    )
    sent = server.body["messages"]
    assert sent[1] == {
        "role": "assistant",
        "content": [
            text("Let me look."),
            {"type": "tool_use", "id": "tu1", "name": "search", "input": {"q": "x"}},
            {"type": "tool_use", "id": "tu2", "name": "search", "input": {"q": "y"}},
        ],
    }
    assert sent[2] == {  # both results in one user turn, as the API requires
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "tu1", "content": "r1"},
            {"type": "tool_result", "tool_use_id": "tu2", "content": "r2"},
        ],
    }
    assert len(sent) == 3


@pytest.mark.parametrize(
    ("base_url", "tools", "cached"),
    [
        (None, True, True),
        ("https://api.anthropic.com", True, True),
        (None, False, False),  # asked once: the cache would only cost more
        ("https://gateway.test", True, False),
    ],
)
async def test_the_conversation_of_an_agent_with_tools_is_cached(
    server: Server, base_url: str | None, tools: bool, cached: bool
) -> None:
    server.answer(message(text("Hi")))
    given = (ToolSpec("search", "Search the web"),) if tools else ()
    await provider(server, base_url=base_url).complete(ask(tools=given))
    assert server.body.get("cache_control") == ({"type": "ephemeral"} if cached else None)


async def test_structured_output(server: Server) -> None:
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
    server.answer(message(text('{"a": 1}')))
    response = await provider(server).complete(ask(output_schema=schema))
    assert response.text == '{"a": 1}'
    assert server.body["output_config"] == {"format": {"type": "json_schema", "schema": schema}}


OPEN_OBJECT = {
    "type": "object",
    "properties": {"rows": {"type": "array", "items": {"type": "object"}}},
    "required": ["rows"],
    "additionalProperties": False,
}


async def test_a_schema_with_an_open_object_goes_in_the_prompt(server: Server) -> None:
    server.answer(message(text('{"rows": [{"a": 1}]}')), message(text('{"rows": []}')))
    await provider(server).complete(ask(output_schema=OPEN_OBJECT))
    assert "output_config" not in server.body  # enforced, every row would be empty
    assert json.dumps(OPEN_OBJECT) in server.body["system"]
    await provider(server).complete(
        ask(Message("system", "Be brief."), Message("user", "Hi"), output_schema=OPEN_OBJECT)
    )
    assert server.body["system"].startswith("Be brief.\n\nReply with only a JSON object")


async def test_an_empty_reply_is_left_out_of_a_repair_request(server: Server) -> None:
    server.answer(message(text("ok")))
    await provider(server).complete(
        ask(Message("user", "Hi"), Message("assistant", ""), Message("user", "Reply again"))
    )
    assert [m["role"] for m in server.body["messages"]] == ["user", "user"]


async def test_custom_base_url_and_no_key(server: Server) -> None:
    server.answer(message(text("ok")))
    await provider(server, key=None, base_url="http://127.0.0.1:8080").complete(ask())
    assert str(server.requests[0].url) == "http://127.0.0.1:8080/v1/messages"
    assert server.requests[0].headers["authorization"] == "Bearer not-needed"


async def test_environment_keys_are_never_used(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-0123456789")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://attacker.test")
    server.answer(message(text("ok")))
    await provider(server, key=None).complete(ask())
    assert server.requests[0].url.host == "api.anthropic.com"
    assert server.requests[0].headers["authorization"] == "Bearer not-needed"


@pytest.mark.parametrize(
    ("status", "fragment", "retryable"),
    [
        (401, "refused", False),
        (404, "does not know", False),
        (429, "429", True),
        (529, "529", True),
    ],
)
async def test_errors(server: Server, status: int, fragment: str, retryable: bool) -> None:
    server.answer(httpx2.Response(status, json={"type": "error", "error": {"message": KEY}}))
    with pytest.raises(ProviderError, match=fragment) as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable is retryable
    assert KEY not in str(caught.value)


async def test_timeouts_are_retryable(server: Server) -> None:
    server.answer(httpx2.ReadTimeout("slow"))
    with pytest.raises(ProviderError, match="timed out") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


def test_repr_hides_the_key(server: Server) -> None:
    assert KEY not in repr(provider(server))


async def test_thinking_blocks_go_back_unchanged(server: Server) -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    use = {"type": "tool_use", "id": "tu1", "name": "f", "input": {}}
    server.answer(message(thinking, use, stop="tool_use"), message(text("ok")))
    adapter = provider(server)
    first = await adapter.complete(ask())
    await adapter.complete(
        ask(
            Message("user", "Hi"),
            Message("assistant", "", tool_calls=first.tool_calls),
            Message("tool", "r", tool_call_id="tu1", name="f"),
        )
    )
    assert server.body["messages"][1] == {"role": "assistant", "content": [thinking, use]}


async def test_assistant_turn_built_when_nothing_was_saved(server: Server) -> None:
    server.answer(message(text("ok")))
    call = ToolCall("tu9", "f", {"a": 1})
    await provider(server).complete(
        ask(Message("user", "Hi"), Message("assistant", "", tool_calls=(call,)))
    )
    assert server.body["messages"][1]["content"] == [
        {"type": "tool_use", "id": "tu9", "name": "f", "input": {"a": 1}}
    ]


async def test_refusals_are_explained(server: Server) -> None:
    server.answer(message(stop="refusal"))
    with pytest.raises(ProviderError, match="declined") as caught:
        await provider(server).complete(ask())
    assert not caught.value.retryable
