"""``http`` steps and ``fetch_url`` send the same requests from a file as from Texo Flow."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest

from tests.conftest import public_resolver
from tests.export.conftest import Town, imported
from texoflow import load
from texoflow.security.secrets import set_secret

FLOW = """
inputs: {name: {type: string}}
outputs: {all: {type: object, from: $call}, id: {type: any, from: $call.body.id}}
nodes:
  call:
    type: http
    method: POST
    url: https://api.example.com/items/new?fixed=1
    query: {q: $inputs.name, page: 2, on: true}
    body: {name: $inputs.name, tags: [a, 2.5, null]}
    headers: {X-Kind: "tea \\"green\\"", Accept: application/json}
    auth: {secret: hooks, scheme: bearer}
    retry: {attempts: 2, backoff_s: 0}
permissions: {network: [api.example.com], secrets: [hooks]}
"""
Sent = list[dict[str, Any]]


def noted(request: Any) -> dict[str, Any]:
    """What a server sees of a request."""
    ignored = {"user-agent", "accept-encoding", "connection"}
    return {
        "method": request.method,
        "target": request.url.raw_path,
        "headers": {k: v for k, v in request.headers.items() if k not in ignored},
        "body": request.content,
    }


def run_twice(
    path: Path, town: Town, answers: list[tuple[int, dict[str, Any]]], **inputs: Any
) -> tuple[tuple[Any, Sent], tuple[Any, Sent]]:
    """The outcome and requests in Texo Flow, and from the file. No request leaves the test."""
    first: Sent = []
    second: Sent = []

    def transport(library: Any, sent: Sent) -> Any:
        waiting = iter(answers)

        def answer(request: Any) -> Any:
            sent.append(noted(request))
            status, content = next(waiting)
            return library.Response(status, **content)

        return library.MockTransport(answer)

    result = load(
        path,
        checkpoints=False,
        resolver=public_resolver,
        http_transport=transport(httpx, first),
    ).run(inputs)
    module = imported(town.export(path))
    with pytest.MonkeyPatch.context() as patch:
        client = partial(httpx2.AsyncClient, transport=transport(httpx2, second))
        patch.setattr(module.httpx2, "AsyncClient", client)
        patch.setenv("TEXO_SECRET_HOOKS", "k-hooks-123456")
        try:
            outputs: Any = asyncio.run(module.run(**inputs))
        except module.StepFailed as error:
            outputs = str(error)
    return (result.outputs if result.status == "completed" else None, first), (outputs, second)


@pytest.fixture
def sdk() -> str:
    return "openai"


@pytest.fixture(autouse=True)
def key() -> None:
    set_secret("hooks", "k-hooks-123456", hosts=["api.example.com"])


def test_a_request_with_everything(town: Town) -> None:
    good = {"json": {"id": 7}, "headers": {"X-Total": "2", "Set-Cookie": "session=abc"}}
    runtime, exported = run_twice(
        town.flow(FLOW), town, [(503, {}), (200, good)], name="gr\u00fcn &"
    )
    assert runtime == exported
    assert exported[0]["id"] == 7
    assert "set-cookie" not in exported[0]["all"]["headers"]
    assert len(exported[1]) == 2
    assert exported[1][0]["headers"]["authorization"] == "Bearer k-hooks-123456"


@pytest.mark.parametrize(
    ("status", "content", "said"),
    [
        (404, {}, "answered 404"),
        (302, {"headers": {"Location": "https://evil.example.net/"}}, "answered 302"),
        (200, {"text": "<html>"}, "did not return valid JSON"),
        (200, {"text": "x" * 1_000_001}, "larger than 1,000,000 bytes"),
    ],
)
def test_answers_that_end_the_step(
    status: int, content: dict[str, Any], said: str, town: Town
) -> None:
    runtime, exported = run_twice(town.flow(FLOW), town, [(status, content)] * 2, name="x")
    assert runtime[0] is None
    assert said in exported[0]
    assert "k-hooks" not in exported[0]
    assert runtime[1] == exported[1]


def test_json_that_starts_with_a_mark(town: Town) -> None:
    good = {"content": b'\xef\xbb\xbf{"id": 7}', "headers": {"Content-Type": "application/json"}}
    runtime, exported = run_twice(town.flow(FLOW), town, [(200, good)], name="x")
    assert runtime == exported
    assert exported[0]["id"] == 7


def test_a_page_as_text(town: Town) -> None:
    path = town.flow(
        """
        outputs: {page: {type: any, from: $page.body}}
        nodes:
          page:
            type: http
            url: https://api.example.com/
            response: text
            auth: {secret: hooks, scheme: header, header: X-Key}
        permissions: {network: ["*.example.com"], secrets: [hooks]}
        """
    )
    page = {
        "content": "caf\u00e9".encode("latin-1"),
        "headers": {"Content-Type": "text/plain; charset=latin-1"},
    }
    runtime, exported = run_twice(path, town, [(200, page)])
    assert runtime == exported
    assert exported[0] == {"page": "caf\u00e9"}
    assert exported[1][0]["headers"]["x-key"] == "k-hooks-123456"


def test_an_agent_reads_a_page(town: Town) -> None:
    with (town.root / "texo.toml").open("a", encoding="utf-8") as file:
        file.write('\n[tools.fetch_url]\nfunction = "texoflow.tools:fetch_url"\n')
        file.write('input_schema = { url = { type = "string" } }\noutput_trust = "untrusted"\n')
    path = town.flow(
        """
        inputs: {url: {type: string}}
        outputs: {page: {type: any, from: $page}}
        nodes: {page: {type: tool, tool: fetch_url, input: {url: $inputs.url}}}
        permissions: {network: [api.example.com]}
        """
    )
    url = "https://api.example.com/a?b=c"
    runtime, exported = run_twice(path, town, [(200, {"text": "long " * 9_000})], url=url)
    assert runtime == exported
    assert len(exported[0]["page"]["text"]) <= 20_000
    runtime, exported = run_twice(path, town, [], url="https://evil.example.net/")
    assert runtime == (None, [])
    assert "not one of the hosts" in exported[0]
    assert exported[1] == []
    runtime, exported = run_twice(path, town, [], url="https://api.example.com:99999/")
    assert runtime == (None, [])
    assert "not a full web address" in exported[0]
    assert exported[1] == []


def test_a_host_the_workflow_may_not_reach(town: Town) -> None:
    from texoflow.export.check import reasons_to_stop
    from texoflow.export.targets import TARGETS

    path = town.flow(FLOW.replace("network: [api.example.com]", "network: [b.example.com]"))
    [reason] = reasons_to_stop(load(path, checkpoints=False), TARGETS["openai"])
    assert "may not reach api.example.com" in reason.message
