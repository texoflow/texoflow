"""Provider connections are closed when a run ends, and never reused by another event loop."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from texoflow import Agent, load
from texoflow.project import Project

ANSWER = {
    "id": "c1",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}
FLOW = """\
version: 1
name: ask
nodes:
  a: {type: llm, model: fast, prompt: hi}
  b: {type: llm, model: fast, prompt: hi}
edges:
  - [a, b]
"""


class LocalModel(ThreadingHTTPServer):
    """A keep-alive OpenAI-compatible server on this computer that counts connections."""

    daemon_threads = True
    opened = 0
    closed = 0
    all_closed: threading.Condition


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: LocalModel

    def setup(self) -> None:
        super().setup()
        with self.server.all_closed:
            self.server.opened += 1

    def finish(self) -> None:
        super().finish()
        with self.server.all_closed:
            self.server.closed += 1
            self.server.all_closed.notify_all()

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["content-length"]))
        body = json.dumps(ANSWER).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib name
        pass


@pytest.fixture
def server() -> Iterator[LocalModel]:
    with LocalModel(("127.0.0.1", 0), Handler) as running:
        running.all_closed = threading.Condition()
        thread = threading.Thread(target=running.serve_forever, daemon=True)
        thread.start()
        yield running
        running.shutdown()
        thread.join()


@pytest.fixture
def proj(tmp_path: Path, server: LocalModel) -> Project:
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "ask.flow.yaml").write_text(FLOW, encoding="utf-8")
    (tmp_path / "texo.toml").write_text(
        '[providers.local]\nkind = "openai_compat"\n'
        f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n\n'
        '[models]\nfast = "local:m"\n',
        encoding="utf-8",
    )
    return Project.load(tmp_path)


def assert_all_closed(server: LocalModel, opened: int) -> None:
    with server.all_closed:
        assert server.all_closed.wait_for(lambda: server.closed == server.opened, timeout=5)
        assert server.opened == opened


def test_a_workflow_can_run_again_and_closes_its_connections(
    proj: Project, server: LocalModel
) -> None:
    flow = load(proj.root / "workflows" / "ask.flow.yaml", project=proj)
    for run in (1, 2, 3):
        flow.run().raise_for_status()
        # One connection per run: the two nodes share it, the next run does not.
        assert_all_closed(server, opened=run)


async def test_runs_at_the_same_time_do_not_close_each_other(
    proj: Project, server: LocalModel
) -> None:
    flow = load(proj.root / "workflows" / "ask.flow.yaml", project=proj)
    results = await asyncio.gather(*(flow.arun() for _ in range(6)))
    assert [r.status for r in results] == ["completed"] * 6
    await asyncio.to_thread(assert_all_closed, server, server.opened)


def test_an_agent_alone_closes_its_connections(proj: Project, server: LocalModel) -> None:
    agent = Agent("Helper", "d", "t", "fast", project=proj)
    assert agent.run("hello").output == {"text": "ok"}
    assert agent.run("again").output == {"text": "ok"}
    assert_all_closed(server, opened=2)
