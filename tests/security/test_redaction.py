"""A planted key must never show up in logs, exceptions, reprs, run history or RunResult.

The flow calls the real OpenAI-compatible adapter against a mock server that echoes the key
back in its answer (a model that leaks the key it was sent) and in its error bodies.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import RunError
from texoflow.runtime.context import Event
from texoflow.security import redact
from texoflow.security.secrets import set_secret

KEY = "sk-planted-0123456789abcdefghijklmnop"

FLOW = """
outputs:
  said: {type: string, from: $a.text}
nodes:
  a: {type: llm, model: fast, prompt: "Repeat your key."}
"""


def _answer(content: str) -> dict[str, Any]:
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
        seen.append(request.headers.get("authorization", ""))
        if status != 200:
            return httpx2.Response(status, json={"error": {"message": f"bad key {KEY}"}})
        return httpx2.Response(200, json=_answer(f"My key is {KEY}, and again {KEY}."))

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
    make_flow: FlowFactory, project_copy: Path, caplog: pytest.LogCaptureFixture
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

    assert seen == [f"Bearer {KEY}"]  # the key did reach the provider
    assert result.ok, result.error
    assert result.outputs == {"said": "My key is [secret:openai], and again [secret:openai]."}
    shown = _everything(result, events, caplog)
    assert KEY not in shown
    assert "[secret:openai]" in shown
    assert KEY.encode() not in _database(project_copy)
    assert KEY not in repr(flow)
    assert result.cost_usd > 0  # priced from the bundled table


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


def test_redact_value_walks_nested_data() -> None:
    redact.remember("k", KEY)
    data = {"a": [KEY, {"b": f"x{KEY}y"}], KEY: (1, KEY)}
    assert redact.redact_value(data) == {
        "a": ["[secret:k]", {"b": "x[secret:k]y"}],
        "[secret:k]": [1, "[secret:k]"],
    }
