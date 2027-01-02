"""A planted key must never show up in logs, exceptions, reprs, run history or RunResult.

The flow calls the real OpenAI adapters, for both of its APIs, against a mock server that echoes
the key back in its answer (a model that leaks the key it was sent) and in its error bodies.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import RunError
from texoflow.runtime.context import Event
from texoflow.security import redact
from texoflow.security.net import fetch
from texoflow.security.permissions import Grant
from texoflow.security.secrets import set_secret
from texoflow.spec.common import Permissions

KEY = "sk-planted-0123456789abcdefghijklmnop"

FLOW = """
outputs:
  said: {type: string, from: $a.text}
nodes:
  a: {type: llm, model: fast, prompt: "Repeat your key."}
"""


@pytest.fixture(params=["responses", "chat_completions"])
def api(request: pytest.FixtureRequest, project_copy: Path) -> str:
    """Which of OpenAI's APIs the project asks."""
    settings = project_copy / "texo.toml"
    text = settings.read_text(encoding="utf-8")
    assert text.count("[providers.openai]\n") == 1
    settings.write_text(
        text.replace("[providers.openai]\n", f'[providers.openai]\napi = "{request.param}"\n'),
        encoding="utf-8",
    )
    return str(request.param)


def _answer(content: str, path: str) -> dict[str, Any]:
    if path.endswith("/responses"):
        part = {"type": "output_text", "text": content, "annotations": []}
        said = {"type": "message", "id": "m1", "role": "assistant", "status": "completed"}
        return {
            "id": "r1",
            "object": "response",
            "created_at": 0,
            "model": "gpt-4.1-mini",
            "status": "completed",
            "output": [{**said, "content": [part]}],
            "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
        }
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-4.1-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    }


def _client(status: int, seen: list[str]) -> httpx2.AsyncClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.url.path} {request.headers.get('authorization', '')}")
        if status != 200:
            return httpx2.Response(status, json={"error": {"message": f"bad key {KEY}"}})
        text = f"My key is {KEY}, and again {KEY}."
        return httpx2.Response(200, json=_answer(text, request.url.path))

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def _everything(result: Any, events: list[Event], caplog: pytest.LogCaptureFixture) -> str:
    """Every place a run's details can be seen, as one string."""
    return "\n".join(
        [
            repr(result),
            str(result.outputs),
            str(result.error),
            json.dumps({k: v.__dict__ for k, v in result.nodes.items()}, default=str),
            repr(events),
            caplog.text,
        ]
    )


def _database(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in (root / ".texo").rglob("*") if p.is_file())


def test_a_leaked_key_is_masked_everywhere(
    make_flow: FlowFactory, project_copy: Path, caplog: pytest.LogCaptureFixture, api: str
) -> None:
    caplog.set_level(logging.DEBUG)
    set_secret("openai", KEY)
    redact.forget_all()  # it must be learned again when the run fetches it
    seen: list[str] = []
    events: list[Event] = []
    flow = make_flow(
        FLOW, provider=None, provider_http_client=_client(200, seen), on_event=events.append
    )
    logging.getLogger("texoflow").warning("the provider said %s", KEY)

    result = flow.run()

    path = {"responses": "/v1/responses", "chat_completions": "/v1/chat/completions"}[api]
    assert seen == [f"{path} Bearer {KEY}"]  # the key did reach the provider
    assert result.ok, result.error
    assert result.outputs == {"said": "My key is [secret:openai], and again [secret:openai]."}
    shown = _everything(result, events, caplog)
    assert KEY not in shown
    assert "[secret:openai]" in shown
    assert KEY.encode() not in _database(project_copy)
    assert KEY not in repr(flow)
    assert result.cost_usd > 0  # priced from the bundled table


@pytest.mark.usefixtures("api")
@pytest.mark.parametrize("status", [401, 400, 500])
def test_provider_errors_never_carry_the_key(
    make_flow: FlowFactory, project_copy: Path, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    set_secret("openai", KEY)
    seen: list[str] = []
    events: list[Event] = []
    flow = make_flow(
        FLOW, provider=None, provider_http_client=_client(status, seen), on_event=events.append
    )
    result = flow.run()
    assert result.status == "failed"
    assert str(status) in (result.error or "")
    assert KEY not in _everything(result, events, caplog)
    assert KEY.encode() not in _database(project_copy)
    with pytest.raises(RunError) as caught:
        result.raise_for_status()
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


def test_key_shaped_text_is_masked_in_errors_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    unknown = "ghp_" + "a" * 36  # never fetched by Texo Flow, but shaped like a GitHub token
    error = RunError(f"Tool failed with token {unknown}", f"Rotate {unknown}")
    assert unknown not in str(error)
    assert unknown not in repr(error)
    logging.getLogger("texoflow").error("got %s", unknown)
    assert unknown not in caplog.text
    assert "[redacted]" in caplog.text


def test_short_values_are_not_masked() -> None:
    redact.remember("pin", "1234")
    assert redact.redact("code 1234") == "code 1234"


def test_the_shortest_value_that_is_masked() -> None:
    redact.remember("code", "12345678")
    assert redact.redact("12345678") == "[secret:code]"
    assert redact.redact_value({"12345678": ["12345678", "1234567"]}) == {
        "[secret:code]": ["[secret:code]", "1234567"]
    }


def test_a_secret_inside_a_longer_one() -> None:
    redact.remember("short", "abcd1234")
    redact.remember("long", "abcd1234-and-more")
    assert redact.redact_value(["abcd1234-and-more", "abcd1234"]) == [
        "[secret:long]",
        "[secret:short]",
    ]


def test_a_large_value_looks_up_the_secrets_once(monkeypatch: pytest.MonkeyPatch) -> None:
    redact.remember("k", KEY)
    looked_up = []
    known = redact._longest_first
    monkeypatch.setattr(redact, "_longest_first", lambda: looked_up.append(1) or known())
    assert redact.redact_value([{"text": KEY}] * 100) == [{"text": "[secret:k]"}] * 100
    assert len(looked_up) == 1


def test_redact_value_walks_nested_data() -> None:
    redact.remember("k", KEY)
    data = {"a": [KEY, {"b": f"x{KEY}y"}], KEY: (1, KEY)}
    assert redact.redact_value(data) == {
        "a": ["[secret:k]", {"b": "x[secret:k]y"}],
        "[secret:k]": [1, "[secret:k]"],
    }


async def test_the_address_of_a_request_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    """httpx logs whole addresses: a query may hold a key, or private data nobody can mask."""
    caplog.set_level(logging.DEBUG)

    async def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    answer = httpx.MockTransport(lambda _: httpx.Response(200))
    grant = Grant.of(Permissions(network=["api.example.com"]))
    await fetch(
        "https://api.example.com/x",
        params={"patient": "Ada"},
        grant=grant,
        resolver=resolver,
        transport=answer,
    )
    assert "Ada" not in caplog.text
    # What the app itself does with httpx is still in its log.
    async with httpx.AsyncClient(transport=answer) as client:
        await client.get("https://own.example.com/y")
    assert "own.example.com/y" in caplog.text


def test_a_log_line_cannot_drive_the_terminal(caplog: pytest.LogCaptureFixture) -> None:
    redact.log.warning("blocked: %s", "a\x1b[2J\nApprove [y/N]: \u202ex")
    assert caplog.messages == ["blocked: a[U+001B][2J[U+000A]Approve [y/N]: [U+202E]x"]
