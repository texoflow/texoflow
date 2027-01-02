"""An adapter the app passes in works for run after run, although each run is a new event loop.

The server keeps connections open between requests and counts them: a connection left over from
an earlier loop would be reused here, and fail, if the adapter still offered it.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
import traceback
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.runtime.test_provider_connections import (
    ANSWER,
    FLOW,
    Handler,
    LocalModel,
    assert_all_closed,
)
from texoflow import Agent, Workflow, load
from texoflow.project import Project
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.base import ChatRequest, Message, ProviderError
from texoflow.providers.gemini import GeminiProvider
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.providers.openai_responses import OpenAIResponsesProvider

KEY = "sk-app-provider-0123456789abcdef"
ANSWERS: dict[str, dict[str, Any]] = {
    "/v1/chat/completions": ANSWER,
    "/v1/messages": {
        "id": "m1",
        "type": "message",
        "role": "assistant",
        "model": "m",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
    "/v1/responses": {
        "id": "r",
        "object": "response",
        "created_at": 0,
        "model": "m",
        "status": "completed",
        "output": [
            {
                "id": "m1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "ok", "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    },
    "/v1/models/m:generateContent": {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP"}
        ],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
    },
}
ADAPTERS = [
    pytest.param(OpenAICompatProvider, "/v1", id="openai_compat"),
    pytest.param(OpenAIResponsesProvider, "/v1", id="openai_responses"),
    pytest.param(AnthropicProvider, "", id="anthropic"),
    pytest.param(GeminiProvider, "", id="gemini"),
]
each_adapter = pytest.mark.parametrize(("cls", "path"), ADAPTERS)


class ApiServer(LocalModel):
    """Answers like the OpenAI, Anthropic and Gemini APIs, and counts requests too."""

    requests = 0
    hang_up = False
    """Close the connection instead of answering."""

    def provider(self, cls: Callable[..., Any] = OpenAICompatProvider, path: str = "/v1") -> Any:
        return cls(api_key=KEY, base_url=f"http://127.0.0.1:{self.server_port}{path}")


class ApiHandler(Handler):
    server: ApiServer

    def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
        self.rfile.read(int(self.headers["content-length"]))
        with self.server.all_closed:
            self.server.requests += 1
        if self.server.hang_up:
            self.close_connection = True
            return
        body = json.dumps(ANSWERS[self.path.split("?")[0]]).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Iterator[ApiServer]:
    with ApiServer(("127.0.0.1", 0), ApiHandler) as running:
        running.all_closed = threading.Condition()
        thread = threading.Thread(target=running.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        yield running
        running.shutdown()
        thread.join()


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    (tmp_path / "ask.flow.yaml").write_text(FLOW, encoding="utf-8")
    (tmp_path / "texo.toml").write_text(
        # Nothing listens here: only the provider the app passes in can answer.
        '[providers.local]\nkind = "openai_compat"\nbase_url = "http://127.0.0.1:9/v1"\n\n'
        '[models]\nfast = "local:m"\n',
        encoding="utf-8",
    )
    return Project.load(tmp_path)


def _flow(proj: Project, provider: Any) -> Workflow:
    return load(proj.root / "ask.flow.yaml", project=proj, provider=provider, checkpoints=False)


@each_adapter
def test_runs_one_after_another(
    proj: Project, server: ApiServer, cls: Callable[..., Any], path: str
) -> None:
    provider = server.provider(cls, path)
    flow = _flow(proj, provider)
    for run in (1, 2, 3):
        flow.run().raise_for_status()
        # The two nodes shared one connection, and it was closed when the run's loop ended.
        assert_all_closed(server, opened=run)
        assert server.requests == 2 * run

    async def in_one_loop() -> None:
        for _ in range(2):
            (await flow.arun()).raise_for_status()
        # Four requests on one connection that is still open: the server does keep them alive.
        assert (server.requests, server.opened, server.closed) == (10, 4, 3)
        await provider.aclose()

    asyncio.run(in_one_loop())
    assert_all_closed(server, opened=4)


@each_adapter
async def test_runs_in_one_loop_share_connections(
    proj: Project, server: ApiServer, cls: Callable[..., Any], path: str
) -> None:
    provider = server.provider(cls, path)
    flow = _flow(proj, provider)
    results = await asyncio.gather(*(flow.arun() for _ in range(6)))
    assert [r.status for r in results] == ["completed"] * 6
    opened = server.opened
    assert opened <= 6
    (await flow.arun()).raise_for_status()
    assert (server.opened, server.closed) == (opened, 0)  # Texo Flow closed none of them
    await provider.aclose()
    await asyncio.to_thread(assert_all_closed, server, opened)


def test_an_agent_alone_can_run_again(proj: Project, server: ApiServer) -> None:
    agent = Agent("Helper", "d", "t", "fast", project=proj, provider=server.provider())
    for run in (1, 2):
        assert agent.run("hello").output == {"text": "ok"}
        assert_all_closed(server, opened=run)


def test_a_closed_provider_stays_closed(proj: Project, server: ApiServer) -> None:
    provider = server.provider()
    flow = _flow(proj, provider)
    flow.run().raise_for_status()
    asyncio.run(provider.aclose())
    assert flow.run().status == "failed"
    assert_all_closed(server, opened=1)


def test_runs_in_two_threads_use_their_own_connections(proj: Project, server: ApiServer) -> None:
    flow = _flow(proj, server.provider())
    both_running = threading.Barrier(2)
    statuses: list[str] = []

    def work() -> None:
        both_running.wait(timeout=5)
        statuses.extend(flow.run().status for _ in range(5))

    threads = [threading.Thread(target=work, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert statuses == ["completed"] * 10
    assert_all_closed(server, opened=10)


def test_aclose_also_closes_connections_of_a_loop_in_another_thread(
    proj: Project, server: ApiServer
) -> None:
    provider = server.provider()
    flow = _flow(proj, provider)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    try:
        result = asyncio.run_coroutine_threadsafe(flow.arun(), loop).result(timeout=10)
        assert result.status == "completed"
        assert (server.opened, server.closed) == (1, 0)
        asyncio.run(provider.aclose())
        assert_all_closed(server, opened=1)  # while the other loop is still running
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def test_aclose_while_the_loop_is_ending(
    proj: Project, server: ApiServer, caplog: pytest.LogCaptureFixture
) -> None:
    provider = server.provider()
    closed: list[bool] = []

    async def cleans_up_late() -> AsyncIterator[None]:
        try:
            yield
        finally:
            await provider.aclose()
            closed.append(True)

    unfinished = cleans_up_late()  # closed by asyncio.run(), together with the connections

    async def main() -> None:
        await anext(unfinished)
        (await _flow(proj, provider).arun()).raise_for_status()

    asyncio.run(main())
    assert closed == [True]
    assert [r.message for r in caplog.records if r.name == "asyncio"] == []
    assert_all_closed(server, opened=1)


def test_a_loop_that_was_not_shut_down_does_not_break_the_next_run(
    proj: Project, server: ApiServer
) -> None:
    flow = _flow(proj, server.provider())
    loop = asyncio.new_event_loop()
    loop.run_until_complete(flow.arun()).raise_for_status()
    loop.close()  # without shutdown_asyncgens(), which asyncio.run() would have called

    def run_and_drop_the_old_connection() -> None:
        flow.run().raise_for_status()
        gc.collect()

    # Too late to close that connection cleanly; asyncio says so, and frees the socket. On Linux and
    # macOS the socket below it says so as well.
    with pytest.warns(ResourceWarning, match=r"unclosed (transport|<socket)"):
        run_and_drop_the_old_connection()
    assert_all_closed(server, opened=2)


def test_proxy_and_certificate_settings_in_the_environment_are_ignored(
    proj: Project, server: ApiServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    flow = _flow(proj, server.provider())
    for _ in range(2):
        flow.run().raise_for_status()


@each_adapter
def test_a_failed_connection_does_not_show_the_key(
    server: ApiServer, cls: Callable[..., Any], path: str
) -> None:
    server.hang_up = True
    provider = server.provider(cls, path)
    ask = ChatRequest(model="m", messages=(Message("user", "x"),))
    with pytest.raises(ProviderError) as caught:
        asyncio.run(provider.complete(ask))
    assert_all_closed(server, opened=1)
    seen = [str(caught.value), repr(provider)]
    chain: list[BaseException] = [caught.value]
    for error in chain:
        chain += [e for e in (error.__cause__, error.__context__) if e is not None]
        for frame, _ in traceback.walk_tb(error.__traceback__):
            if "texoflow" in frame.f_globals.get("__name__", ""):
                seen += map(repr, frame.f_locals.values())
    assert any("PerLoopTransport" in text for text in seen)  # its frames were looked at
    assert KEY not in "\n".join(seen)
