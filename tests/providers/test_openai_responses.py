"""OpenAI's Responses API against a mock server (no network, no real key)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.project import ModelRef, Project
from texoflow.providers.base import (
    ChatRequest,
    Message,
    ProviderError,
    ToolSpec,
    Usage,
)
from texoflow.providers.fake import Recorder, Replayer
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.providers.openai_responses import ITEMS, OpenAIResponsesProvider
from texoflow.runtime.context import Providers

KEY = "sk-test-openai-0123456789abcdef"
TOOL = ToolSpec("search", "Search the web", {"type": "object", "properties": {"q": {}}})
REASONING = {
    "id": "rs_1",
    "type": "reasoning",
    "summary": [],
    "encrypted_content": "gAAAAABn-_" * 40,
    "a_field_of_tomorrow": {"kept": True},
}


def said(text: str, **more: Any) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
        **more,
    }


def wants(call_id: str = "call_1", arguments: str = '{"q": "x"}', **more: Any) -> dict[str, Any]:
    return {
        "id": f"fc_{call_id}",
        "type": "function_call",
        "status": "completed",
        "call_id": call_id,
        "name": "search",
        "arguments": arguments,
        **more,
    }


def answer(*output: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6.3-astra",
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": list(output),
        "usage": {
            "input_tokens": 11,
            "input_tokens_details": {"cached_tokens": 4, "cache_write_tokens": 5},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 3},
            "total_tokens": 18,
        },
        **more,
    }


def provider(server: Server) -> OpenAIResponsesProvider:
    return OpenAIResponsesProvider(api_key=KEY, http_client=server.client())


def ask(*messages: Message, model: str = "gpt-6.3-astra", **options: Any) -> ChatRequest:
    return ChatRequest(
        model=model, messages=messages or (Message("user", "Hello"),), temperature=0.4, **options
    )


async def test_text_answer_and_usage(server: Server) -> None:
    server.answer(answer(REASONING, said("Hello "), said("there")))
    response = await provider(server).complete(
        ask(Message("system", "Be brief."), Message("user", "Hello"))
    )
    assert response.text == "Hello there"
    assert response.stop_reason == "stop"
    assert response.usage == Usage(11, 7, 4, 5)
    assert response.cost_usd is None  # the runtime prices it
    request = server.requests[0]
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert server.body == {
        "model": "gpt-6.3-astra",
        "input": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hello"},
        ],
        "store": False,
        "max_output_tokens": 32_000,
    }


async def test_everything_the_model_gave_goes_back_unchanged(server: Server) -> None:
    turn = [
        said("I will look that up.", phase="commentary"),
        REASONING,
        wants("call_1"),
        {**REASONING, "id": "rs_2", "content": None},
        wants("call_2", ""),
    ]
    server.answer(answer(*turn), answer(said("done", phase="final_answer")))
    adapter = provider(server)
    first = await adapter.complete(ask(tools=(TOOL,)))
    assert [(c.id, c.name, c.arguments) for c in first.tool_calls] == [
        ("call_1", "search", {"q": "x"}),
        ("call_2", "search", {}),
    ]
    assert first.stop_reason == "tool_calls"
    assert server.body["tools"] == [
        {
            "type": "function",
            "name": "search",
            "description": "Search the web",
            "parameters": {"type": "object", "properties": {"q": {}}},
            "strict": False,
        }
    ]
    assert "reasoning" not in server.body  # the model decides how much it thinks
    second = await adapter.complete(
        ask(
            Message("user", "Find x"),
            Message("assistant", first.text, tool_calls=first.tool_calls),
            Message("tool", '{"r": 1}', tool_call_id="call_1", name="search"),
            Message("tool", "nothing", tool_call_id="call_2", name="search"),
            tools=(TOOL,),
        )
    )
    assert server.body["input"] == [
        {"role": "user", "content": "Find x"},
        *turn,
        {"type": "function_call_output", "call_id": "call_1", "output": '{"r": 1}'},
        {"type": "function_call_output", "call_id": "call_2", "output": "nothing"},
    ]
    assert second.text == "done"


@pytest.mark.parametrize("why", ["another model", "another provider", "nothing kept"])
async def test_what_another_model_thought_is_not_sent(server: Server, why: str) -> None:
    """Only the model that wrote the encrypted reasoning can read it."""
    server.answer(answer(REASONING, said("Wait.", phase="commentary"), wants()), answer(said("ok")))
    adapter = provider(server)
    first = (await adapter.complete(ask(tools=(TOOL,)))).tool_calls
    if why != "another model":
        data = {} if why == "nothing kept" else {"anthropic_content": "[]"}
        first = (replace(first[0], provider_data=data),)
    later = ask(Message("assistant", "Let me see.", tool_calls=first), tools=(TOOL,))
    if why == "another model":
        later = replace(later, model="gpt-6-luna")
    await adapter.complete(later)
    assert server.body["input"] == [
        {"role": "assistant", "content": "Let me see."},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "search",
            "arguments": '{"q": "x"}',
        },
    ]


async def test_the_calls_also_work_through_the_older_api(server: Server) -> None:
    server.answer(answer(REASONING, wants()), {"error": "enough"})
    first = (await provider(server).complete(ask(tools=(TOOL,)))).tool_calls
    older = OpenAICompatProvider(
        api_key=KEY, base_url="https://gateway.test/v1", http_client=server.client()
    )
    with pytest.raises(ProviderError):
        await older.complete(ask(Message("assistant", "", tool_calls=first)))
    sent = server.body["messages"][0]["tool_calls"]
    assert [call["id"] for call in sent] == ["call_1"]
    assert "encrypted" not in json.dumps(server.body)


async def test_an_empty_reply_is_left_out_of_a_repair_request(server: Server) -> None:
    server.answer(answer(said("ok")))
    await provider(server).complete(ask(Message("assistant", ""), Message("user", "Again")))
    assert server.body["input"] == [{"role": "user", "content": "Again"}]


@pytest.mark.parametrize(
    ("model", "asked", "sent", "temperature"),
    [
        ("gpt-6.3-astra", None, 32_000, None),
        ("gpt-6.3-astra", 500, 500, None),
        ("gpt-6.3-astra", 5, 16, None),  # OpenAI refuses less
        ("o4-mini", None, 32_000, None),
        ("gpt-5.4", None, 32_000, 0.4),
        ("gpt-4o", None, None, 0.4),  # its own limit is lower, and 32,000 would be refused
        ("gpt-5-chat-latest", None, None, 0.4),
        ("gpt-4o", 500, 500, 0.4),
    ],
)
async def test_limits_and_temperature(
    server: Server, model: str, asked: int | None, sent: int | None, temperature: float | None
) -> None:
    server.answer(answer(said("ok")))
    await provider(server).complete(ask(model=model, max_tokens=asked))
    assert server.body.get("max_output_tokens") == sent
    assert server.body.get("temperature") == temperature


async def test_structured_output(server: Server) -> None:
    schema = {
        "type": "object",
        "properties": {"label": {"type": "string"}},
        "required": ["label"],
        "additionalProperties": False,
    }
    server.answer(answer(said('{"label": "a"}')), answer(said("{}")))
    response = await provider(server).complete(ask(output_schema=schema))
    assert response.text == '{"label": "a"}'
    format_ = {"type": "json_schema", "name": "output", "schema": schema, "strict": True}
    assert server.body["text"] == {"format": format_}
    await provider(server).complete(ask(output_schema={**schema, "required": []}))
    assert server.body["text"]["format"]["strict"] is False


@pytest.mark.parametrize(
    ("output", "text"),
    [
        ([said("On it.", phase="commentary"), said("42", phase="final_answer")], "42"),
        ([said("On it.", phase="commentary"), said("42")], "42"),
        ([said("On it.", phase="commentary")], "On it."),  # better than nothing
        ([REASONING], ""),
        ([], ""),
        ([{"id": "x", "type": "something_new"}, said("42")], "42"),
    ],
)
async def test_what_counts_as_the_answer(server: Server, output: Any, text: str) -> None:
    server.answer(answer(*output))
    assert (await provider(server).complete(ask())).text == text


# ---------------------------------------------------------------- answers that cannot be used


def stopped(reason: str, *output: dict[str, Any]) -> dict[str, Any]:
    return answer(*output, status="incomplete", incomplete_details={"reason": reason})


@pytest.mark.parametrize("reason", ["max_output_tokens", "a_reason_of_tomorrow"])
async def test_half_an_answer_is_marked_as_such(server: Server, reason: str) -> None:
    server.answer(stopped(reason, said("Once upon", status="incomplete")))
    response = await provider(server).complete(ask())
    assert response.text == "Once upon"
    assert response.cut_off


async def test_a_filtered_answer_is_marked_as_such(server: Server) -> None:
    server.answer(stopped("content_filter", said("Once upon")))
    assert (await provider(server).complete(ask())).filtered


@pytest.mark.parametrize(
    ("body", "text", "retryable"),
    [
        (stopped("max_output_tokens", REASONING, wants(arguments='{"q": "ha')), "cut off", True),
        (stopped("content_filter", wants(arguments='{"q": "ha')), "cut off", True),
        (stopped("content_filter"), "content filter", False),
        (answer(wants(arguments="{not json")), "tool 'search'", True),
        (
            answer(said("") | {"content": [{"type": "refusal", "refusal": f"No. {KEY}"}]}),
            "declined to answer: No.",
            False,
        ),
        (
            answer(status="failed", error={"code": "server_error", "message": KEY}),
            "could not finish the answer (server_error)",
            True,
        ),
        (
            answer(status="failed", error={"code": "rate_limit_exceeded", "message": KEY}),
            "(rate_limit_exceeded)",
            True,
        ),
        (
            answer(status="failed", error={"code": "invalid_prompt", "message": KEY}),
            "(invalid_prompt)",
            False,
        ),
        (answer(status="failed", error={"code": KEY, "message": ""}), "finish the answer.", False),
        (answer(status="cancelled"), "(cancelled)", False),
    ],
)
async def test_answers_that_cannot_be_used(
    server: Server, body: Any, text: str, retryable: bool
) -> None:
    server.answer(body)
    with pytest.raises(ProviderError) as caught:
        await provider(server).complete(ask())
    assert text in str(caught.value)
    assert caught.value.retryable is retryable
    assert KEY not in str(caught.value)
    assert caught.value.usage == Usage(11, 7, 4, 5)  # it was paid for


@pytest.mark.parametrize(
    ("status", "param", "text", "retryable"),
    [
        (400, "max_output_tokens", "because of its 'max_output_tokens'", False),
        (400, "text.format.schema", "because of its 'text.format.schema'", False),
        (400, "input[3].id", "rejected the request (400", False),
        (401, None, "refused the API key", False),
        (404, None, "does not know this model", False),
        (429, None, "answered 429", True),
        (500, None, "answered 500", True),
    ],
)
async def test_http_errors(
    server: Server, status: int, param: Any, text: str, retryable: bool
) -> None:
    server.answer(httpx2.Response(status, json={"error": {"message": KEY, "param": param}}))
    with pytest.raises(ProviderError) as caught:
        await provider(server).complete(ask())
    assert text in str(caught.value)
    assert caught.value.retryable is retryable
    assert KEY not in str(caught.value)


# ---------------------------------------------------------------- around it


async def test_a_recording_can_be_played_again(server: Server, tmp_path: Path) -> None:
    """The model's reasoning is a part of the next question, so it must be kept as it is."""
    server.answer(answer(REASONING, wants()), answer(said("done")))
    path = tmp_path / "a.recording.json"

    async def talk(adapter: Any) -> str:
        first = await adapter.complete(ask(tools=(TOOL,)))
        assert ITEMS in first.tool_calls[0].provider_data
        turn = Message("assistant", first.text, tool_calls=first.tool_calls)
        result = Message("tool", "r", tool_call_id="call_1")
        return str((await adapter.complete(ask(turn, result, tools=(TOOL,)))).text)

    assert await talk(Recorder(provider(server), path)) == "done"
    assert await talk(Replayer(path)) == "done"


async def test_the_longest_answer_is_set_aside_in_the_budget(tmp_path: Path) -> None:
    (tmp_path / "texo.toml").write_text(
        '[providers.openai]\nkind = "openai_compat"\napi_key = "secret:openai"\n',
        encoding="utf-8",
    )
    providers = Providers(Project.load(tmp_path))
    ref = ModelRef("openai", "gpt-6.3-astra")
    new, old = (cls(api_key=KEY) for cls in (OpenAIResponsesProvider, OpenAICompatProvider))
    most = providers.estimate(ref, ask(), new, longest=True)
    assert most == pytest.approx(2 * providers.estimate(ref, ask(), old, longest=True), rel=0.01)
    recorded = Recorder(new, tmp_path / "r.json")
    assert providers.estimate(ref, ask(), recorded, longest=True) == most


def test_repr_hides_the_key(server: Server) -> None:
    assert repr(provider(server)) == "OpenAIResponsesProvider(name='openai', base_url=None)"
