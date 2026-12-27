"""The OpenAI-compatible adapter against a mock server (no network, no real key)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.providers.base import (
    ChatRequest,
    Message,
    ProviderError,
    ToolCall,
    ToolSpec,
    Usage,
)
from texoflow.providers.openai_compat import OpenAICompatProvider

KEY = "sk-test-openai-0123456789abcdef"
SCHEMA = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
    "additionalProperties": False,
}


def completion(content: str | None = "hi", tool_calls: Any = None, **message: Any) -> dict:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": tool_calls,
                    **message,
                },
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def provider(server: Server, key: str | None = KEY, base_url: str | None = None) -> Any:
    return OpenAICompatProvider(
        api_key=key, base_url=base_url or "https://llm.test/v1", http_client=server.client()
    )


def ask(*messages: Message, **options: Any) -> ChatRequest:
    return ChatRequest(
        model="gpt-test", messages=messages or (Message("user", "Hello"),), **options
    )


async def test_arguments_may_come_as_an_object(server: Server) -> None:
    """OpenAI sends them as text. Some servers that speak its API do not."""
    call = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": {"q": 1}}}
    server.answer(completion(None, [call]))
    response = await provider(server).complete(ask())
    assert response.tool_calls[0].arguments == {"q": 1}


async def test_null_as_arguments_means_none(server: Server) -> None:
    """What some servers send for a tool that takes nothing."""
    call = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "null"}}
    server.answer(completion(None, [call]))
    response = await provider(server).complete(ask())
    assert response.tool_calls[0].arguments == {}


async def test_an_answer_stopped_by_a_content_filter_is_an_error(server: Server) -> None:
    answer = completion(None)
    answer["choices"][0]["finish_reason"] = "content_filter"
    server.answer(answer)
    with pytest.raises(ProviderError, match="content filter") as caught:
        await provider(server).complete(ask())
    assert "different model" in caught.value.fix
    assert caught.value.usage == Usage(11, 7)  # it was paid for


async def test_a_tool_call_that_was_cut_off_says_so(server: Server) -> None:
    half = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": '{"q": "ha'}}
    answer = completion(None, [half])
    answer["choices"][0]["finish_reason"] = "length"
    server.answer(answer)
    with pytest.raises(ProviderError, match="'f' was cut off") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable
    assert caught.value.usage == Usage(11, 7)  # it was paid for


async def test_text_answer_and_usage(server: Server) -> None:
    server.answer(completion("Hello there"))
    response = await provider(server).complete(
        ask(Message("system", "Be brief."), Message("user", "Hello"), max_tokens=50)
    )
    assert response.text == "Hello there"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (11, 7)
    assert response.cost_usd is None  # the runtime prices it
    request = server.requests[0]
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = server.body
    assert body["model"] == "gpt-test"
    assert body["max_tokens"] == 50
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hello"},
    ]
    assert "tools" not in body
    assert "response_format" not in body


async def test_tool_calls_round_trip(server: Server) -> None:
    calls = [
        {"id": "t1", "type": "function", "function": {"name": "search", "arguments": '{"q":"x"}'}},
        {"id": "t2", "type": "function", "function": {"name": "search", "arguments": ""}},
    ]
    server.answer(completion(None, calls), completion("done"))
    tool = ToolSpec("search", "Search the web", {"type": "object", "properties": {}})
    adapter = provider(server)
    first = await adapter.complete(ask(tools=(tool,)))
    assert first.tool_calls == (
        ToolCall("t1", "search", {"q": "x"}),
        ToolCall("t2", "search", {}),
    )
    assert first.stop_reason == "tool_calls"
    assert server.body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "search",
                "description": "Search the web",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    await adapter.complete(
        ask(
            Message("user", "Find x"),
            Message("assistant", "", tool_calls=first.tool_calls),
            Message("tool", '{"r": 1}', tool_call_id="t1", name="search"),
            tools=(tool,),
        )
    )
    sent = server.body["messages"]
    assert sent[1]["tool_calls"][0] == {
        "id": "t1",
        "type": "function",
        "function": {"name": "search", "arguments": '{"q": "x"}'},
    }
    assert sent[1]["content"] is None
    assert sent[2] == {"role": "tool", "tool_call_id": "t1", "content": '{"r": 1}'}


@pytest.mark.parametrize(
    ("schema", "strict"),
    [
        (SCHEMA, True),
        ({**SCHEMA, "required": []}, False),
        ({**SCHEMA, "additionalProperties": True}, False),
        ({"type": "array", "items": {**SCHEMA, "required": []}}, False),
    ],
)
async def test_structured_output(server: Server, schema: dict, strict: bool) -> None:
    server.answer(completion('{"label": "a"}'))
    response = await provider(server).complete(ask(output_schema=schema))
    assert response.text == '{"label": "a"}'
    assert server.body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "output", "schema": schema, "strict": strict},
    }


OPENAI = "https://api.openai.com/v1"
TOOL = ToolSpec("search", "Search the web", {"type": "object", "properties": {}})


@pytest.mark.parametrize(
    ("model", "taken"),
    [
        ("gpt-6-luna", False),
        ("gpt-6.3-astra", False),
        ("gpt-7", False),
        ("gpt-6-luna-2026-09-01", False),
        ("openai/gpt-6.2-sol:free", False),  # through a gateway
        ("gpt-5.6-terra", False),
        ("gpt-5.5", False),
        ("gpt-5.4-pro", False),
        ("gpt-5", False),
        ("gpt-5-mini", False),
        ("o3", False),
        ("o4-mini", False),
        ("gpt-5.4", True),
        ("gpt-5.4-mini", True),
        ("gpt-5.1-2025-11-13", True),
        ("gpt-5-chat-latest", True),
        ("gpt-4.1-mini", True),
        ("gpt-4o", True),
        ("gpt-oss:20b", True),
        ("llama3.2", True),
        ("openai/gpt-oss-120b", True),
        ("o3x-local", True),
    ],
)
async def test_temperature_is_only_sent_to_models_that_take_it(
    server: Server, model: str, taken: bool
) -> None:
    server.answer(completion())
    request = ChatRequest(model=model, messages=(Message("user", "Hi"),), temperature=0.4)
    await provider(server).complete(request)
    assert server.body.get("temperature") == (0.4 if taken else None)
    assert ("temperature" in server.body) is taken


async def test_openai_itself_gets_the_new_name_of_the_token_limit(server: Server) -> None:
    server.answer(completion(), completion())
    await provider(server, base_url=OPENAI).complete(ask(max_tokens=50))
    assert server.body["max_completion_tokens"] == 50
    assert "max_tokens" not in server.body
    await provider(server, base_url="http://127.0.0.1:11434/v1").complete(ask(max_tokens=50))
    assert server.body["max_tokens"] == 50  # an older Ollama ignores the new name
    assert "max_completion_tokens" not in server.body


@pytest.mark.parametrize(
    ("model", "base_url", "tools", "effort"),
    [
        ("gpt-6-luna", OPENAI, (TOOL,), "none"),
        ("gpt-5.6-sol-2026-05-01", OPENAI, (TOOL,), "none"),
        ("gpt-6-luna", OPENAI, (), None),  # without tools it may reason
        ("gpt-5.4", OPENAI, (TOOL,), None),
        ("gpt-6-luna", "https://llm.test/v1", (TOOL,), None),
    ],
)
async def test_tools_on_reasoning_models(
    server: Server, model: str, base_url: str, tools: Any, effort: str | None
) -> None:
    server.answer(completion())
    request = ChatRequest(model=model, messages=(Message("user", "Hi"),), tools=tools)
    await provider(server, base_url=base_url).complete(request)
    assert server.body.get("reasoning_effort") == effort


@pytest.mark.parametrize("status", [400, 404])
async def test_a_model_without_tools_says_which_to_use(server: Server, status: int) -> None:
    refused = httpx2.Response(status, json={"error": {"message": "use /v1/responses"}})
    server.answer(refused, refused, refused)
    asked = ChatRequest(model="gpt-6.2-sol", messages=(Message("user", "Hi"),), tools=(TOOL,))
    with pytest.raises(ProviderError, match=r"gpt-6\.2-sol takes no tools") as caught:
        await provider(server, base_url=OPENAI).complete(asked)
    assert "gpt-6-luna" in caught.value.fix
    for base_url, request in ((None, asked), (OPENAI, replace(asked, tools=()))):
        with pytest.raises(ProviderError) as other:  # another server, or a call without tools
            await provider(server, base_url=base_url).complete(request)
        assert "takes no tools" not in str(other.value)


@pytest.mark.parametrize(
    ("param", "named"), [("temperature", True), (f"x {KEY}", False), (None, False), (3, False)]
)
async def test_a_rejected_setting_is_named(server: Server, param: Any, named: bool) -> None:
    server.answer(httpx2.Response(400, json={"error": {"message": KEY, "param": param}}))
    with pytest.raises(ProviderError, match="rejected the request") as caught:
        await provider(server).complete(ask())
    assert ("because of its 'temperature'" in str(caught.value)) is named
    assert KEY not in str(caught.value)


async def test_local_servers_need_no_key(server: Server) -> None:
    server.answer(completion())
    await provider(server, key=None, base_url="http://127.0.0.1:11434/v1").complete(ask())
    assert server.requests[0].headers["authorization"] == "Bearer not-needed"


@pytest.mark.parametrize(
    ("status", "text", "retryable"),
    [
        (401, "refused the API key", False),
        (403, "refused the API key", False),
        (404, "does not know this model", False),
        (400, "rejected the request", False),
        (429, "answered 429", True),
        (500, "answered 500", True),
        (503, "answered 503", True),
        (418, "call failed", False),
    ],
)
async def test_http_errors(server: Server, status: int, text: str, retryable: bool) -> None:
    server.answer(httpx2.Response(status, json={"error": {"message": f"echo {KEY}"}}))
    with pytest.raises(ProviderError) as caught:
        await provider(server).complete(ask())
    assert text in str(caught.value)
    assert caught.value.retryable is retryable
    assert KEY not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (httpx2.ReadTimeout("slow"), "timed out"),
        (httpx2.ConnectError("down"), "could not be reached"),
    ],
)
async def test_transport_errors_are_retryable(server: Server, error: Exception, text: str) -> None:
    server.answer(error)
    with pytest.raises(ProviderError, match=text) as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


async def test_an_unreachable_local_server_says_how_to_start_it(server: Server) -> None:
    server.answer(httpx2.ConnectError("down"))
    local = provider(server, key=None, base_url="http://127.0.0.1:11434/v1")
    with pytest.raises(ProviderError, match="could not be reached") as caught:
        await local.complete(ask())
    assert "ollama serve" in caught.value.fix
    server.answer(httpx2.ConnectError("down"))
    with pytest.raises(ProviderError) as remote:
        await provider(server).complete(ask())
    assert "Try again later" in remote.value.fix


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", "[" * 100_000])
async def test_bad_tool_arguments_are_retryable(server: Server, arguments: str) -> None:
    call = {"id": "t", "type": "function", "function": {"name": "f", "arguments": arguments}}
    server.answer(completion(None, [call]))
    with pytest.raises(ProviderError, match="tool 'f'") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


async def test_refusal_and_empty_answers(server: Server) -> None:
    server.answer(completion(None, refusal="I can't help with that."))
    with pytest.raises(ProviderError, match="declined to answer: I can't help"):
        await provider(server).complete(ask())
    server.answer({**completion(), "choices": []})
    with pytest.raises(ProviderError, match="no answer") as caught:
        await provider(server).complete(ask())
    assert caught.value.retryable


async def test_missing_usage(server: Server) -> None:
    server.answer({**completion("x"), "usage": None})
    response = await provider(server).complete(ask())
    assert response.usage.input_tokens == response.usage.output_tokens == 0


def test_repr_hides_the_key(server: Server) -> None:
    adapter = provider(server)
    assert KEY not in repr(adapter)
    assert repr(adapter) == "OpenAICompatProvider(name='openai', base_url='https://llm.test/v1')"
