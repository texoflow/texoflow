"""Server-Sent Events: runs, file changes, slow readers and a clean stop."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from uvicorn.protocols.http.h11_impl import H11Protocol
from watchfiles import Change

from tests.conftest import public_resolver
from tests.studio.conftest import TICKET, TO_APPROVAL, serving
from texoflow.providers import FakeProvider
from texoflow.studio import events, watch
from texoflow.studio.events import Hub, sse


def _origin(base: str) -> dict[str, str]:
    return {"origin": base.partition("/s/")[0]}


def _events(response: httpx.Response) -> Iterator[dict[str, Any]]:
    for line in response.iter_lines():
        if line.startswith("data: "):
            yield json.loads(line.removeprefix("data: "))


def test_runs_and_file_changes_reach_an_open_page(triage_root: Path) -> None:
    options = {"provider": FakeProvider(TO_APPROVAL), "resolver": public_resolver}
    with (
        serving(triage_root, load_options=options) as base,
        httpx.Client(timeout=20) as client,
        client.stream("GET", f"{base}/api/events") as stream,
    ):
        assert stream.headers["content-type"].startswith("text/event-stream")
        seen = _events(stream)
        body = {"flow": "support_triage", "inputs": TICKET}
        run_id = client.post(f"{base}/api/runs", json=body, headers=_origin(base)).json()["run_id"]
        kinds = []
        for event in seen:
            if event["type"] == "run":
                assert event["run_id"] == run_id
                kinds.append((event["kind"], event["node"]))
            if event.get("kind") == "run_finished":
                assert event["data"]["status"] == "paused"
                break
        assert kinds[0] == ("run_started", None)
        assert ("node_finished", "classify") in kinds
        assert ("approval_needed", "approve") in kinds

        path = triage_root / "agents" / "billing_agent.agent.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "# edited by hand\n", encoding="utf-8")
        change = next(e for e in seen if e["type"] == "files" and e["agents"])
        assert change["agents"] == ["billing_agent"]


def test_a_folder_created_later_is_watched_too(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "texo.toml").write_text("", encoding="utf-8")
    with (
        serving(root) as base,
        httpx.Client(timeout=20) as client,
        client.stream("GET", f"{base}/api/events") as stream,
    ):
        seen = _events(stream)
        time.sleep(0.5)  # let watching begin
        (root / "agents").mkdir()
        assert next(seen)["config"] is True
        time.sleep(0.5)
        (root / "agents" / "new.agent.yaml").write_text("version: 1\n", encoding="utf-8")
        assert next(e for e in seen if e["agents"])["agents"] == ["new"]


def test_an_open_page_does_not_keep_the_server_from_stopping(tmp_path: Path) -> None:
    (tmp_path / "texo.toml").write_text("", encoding="utf-8")
    ended = threading.Event()

    def read(base: str, ready: threading.Event) -> None:
        with httpx.stream("GET", f"{base}/api/events", timeout=20) as stream:
            ready.set()
            for _ in stream.iter_lines():
                pass
        ended.set()

    ready = threading.Event()
    with serving(tmp_path) as base:
        reader = threading.Thread(target=read, args=(base, ready))
        reader.start()
        assert ready.wait(10)
        started = time.monotonic()
    assert time.monotonic() - started < 2.5  # not the 3 s graceful timeout
    assert ended.wait(5)
    reader.join(5)


async def test_a_page_that_stops_reading_is_disconnected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "QUEUE_SIZE", 3)
    hub = Hub()
    stream = hub.stream()
    assert (await anext(stream)).startswith("retry:")
    for number in range(5):
        hub.publish({"n": number})
    assert not hub._listeners
    assert [chunk async for chunk in stream] == []


async def test_quiet_streams_send_a_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "HEARTBEAT_S", 0.01)
    stream = Hub().stream()
    await anext(stream)
    assert (await anext(stream)).startswith(":")
    await stream.aclose()


async def test_the_number_of_open_pages_is_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "MAX_LISTENERS", 1)
    hub = Hub()
    first = hub.stream()
    await anext(first)
    assert hub.full
    assert [chunk async for chunk in hub.stream()] == []
    await first.aclose()
    assert not hub.full


def test_values_cannot_forge_an_event() -> None:
    text = sse({"value": "a\n\ndata: {}\r\u2028b"})
    assert text.count("\n") == 2
    assert text.endswith("\n\n")


@pytest.mark.parametrize(
    ("change", "path", "expected"),
    [
        (Change.modified, "texo.toml", {"config": True}),
        (Change.added, "workflows", {"config": True}),
        (Change.modified, "workflows", None),
        (Change.modified, "workflows/a.flow.yaml", {"flows": ["a"]}),
        (Change.modified, "workflows/a.layout.json", {"flows": ["a"]}),
        (Change.added, "workflows/.a.flow.yaml.x1.tmp", None),
        (Change.modified, "agents/b.agent.yaml", {"agents": ["b"]}),
        (Change.modified, "prompts/c.md", {"prompts": True}),
        (Change.modified, ".agents/skills/house-style/SKILL.md", {"prompts": True}),
        (Change.modified, "src/app.py", None),
        (Change.modified, "../elsewhere/texo.toml", None),
    ],
)
def test_what_a_change_means(
    tmp_path: Path, change: Change, path: str, expected: dict[str, Any] | None
) -> None:
    event = watch.describe(tmp_path, {(change, str((tmp_path / path).resolve()))})
    if expected is None:
        assert event is None
    else:
        assert event is not None
        assert {k: v for k, v in event.items() if v and k != "type"} == expected


@pytest.mark.skipif(sys.platform != "win32", reason="works around asyncio on Windows")
def test_a_browser_that_cuts_the_connection_does_not_delay_the_stop(
    triage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reset arrives at the worst moment: when asyncio shuts the socket down."""

    class Gone(socket.socket):
        def shutdown(self, how: int) -> None:
            raise ConnectionResetError(10054, "cut off by the browser")

    real = H11Protocol.connection_made

    def made(self: H11Protocol, transport: Any) -> None:
        transport._sock = Gone(fileno=transport._sock.detach())
        real(self, transport)

    monkeypatch.setattr(H11Protocol, "connection_made", made)
    with serving(triage_root) as base:
        port = int(base.removeprefix("http://127.0.0.1:").partition("/")[0])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
            client.sendall(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
            assert client.recv(1024).startswith(b"HTTP/1.1 403")
        stopping = time.monotonic()
    assert time.monotonic() - stopping < 2.5  # the server gives open connections 3 seconds
