"""A Studio app over a copy of the fixture project, reached the way its own page reaches it."""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from tests.conftest import FIXTURE_PROJECT, public_resolver
from texoflow.cli.scaffold import init_project
from texoflow.providers import FakeProvider
from texoflow.studio.server import Server, bind, create_app

PORT = 4747
TOKEN = "test-token"
ORIGIN = f"http://127.0.0.1:{PORT}"


@dataclass
class Studio:
    root: Path
    client: TestClient
    provider: FakeProvider

    def get(self, path: str, **options: Any) -> Any:
        return self.client.get(f"/s/{TOKEN}{path}", **options)

    def send(self, method: str, path: str, body: Any = None, **options: Any) -> Any:
        headers = {"origin": ORIGIN, **options.pop("headers", {})}
        return self.client.request(
            method, f"/s/{TOKEN}{path}", json={} if body is None else body, headers=headers
        )


@pytest.fixture
def static(tmp_path: Path) -> Path:
    """A stand-in for the built frontend, so these tests do not need Node.js."""
    folder = tmp_path / "static"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>Studio</title>", encoding="utf-8")
    (folder / "assets" / "app.js").write_text("export {};", encoding="utf-8")
    return folder


MakeStudio = Callable[..., Studio]


@pytest.fixture
def make_studio(tmp_path: Path, static: Path) -> Iterator[MakeStudio]:
    opened: list[TestClient] = []

    def build(
        replies: list[Any] | None = None,
        root: Path | None = None,
        provider: FakeProvider | None = None,
        tools: dict[str, Any] | None = None,
    ) -> Studio:
        if root is None:
            root = tmp_path / "project"
            shutil.copytree(FIXTURE_PROJECT, root)
        provider = provider or FakeProvider(replies or [])
        app = create_app(
            root,
            port=PORT,
            token=TOKEN,
            static=static,
            load_options={
                "provider": provider,
                "resolver": public_resolver,
                **({"tools": tools} if tools else {}),
            },
        )
        client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return Studio(root, client, provider)

    yield build
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def studio(make_studio: MakeStudio) -> Studio:
    return make_studio()


TICKET = {"ticket": "I was charged twice"}
TO_APPROVAL: list[Any] = [
    {"category": "billing", "urgent": False},
    {"reply": "Sorry! We refunded the second charge."},
]
"""Model answers that take support_triage up to its approval step."""


@pytest.fixture
def triage_root(tmp_path: Path) -> Path:
    root = tmp_path / "triage"
    init_project(root, "support_triage")
    return root


@pytest.fixture
def triage(make_studio: MakeStudio, triage_root: Path) -> Studio:
    return make_studio(TO_APPROVAL, triage_root)


def wait_for_run(studio: Studio, run_id: str, *statuses: str) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        run: dict[str, Any] = studio.get(f"/api/runs/{run_id}").json()
        if run["status"] in statuses and not run["active"]:
            return run
        time.sleep(0.02)
    raise AssertionError(f"run is still {run['status']}, expected {statuses}")


@contextmanager
def serving(root: Path, **options: Any) -> Iterator[str]:
    """A real server on a free port, in a thread. Yields the session address."""
    sock = bind(0)
    port = sock.getsockname()[1]
    app = create_app(root, port=port, **options)
    server = Server(app)
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]))
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}{app.base}"
    finally:
        server.stop()
        thread.join(15)
        sock.close()
        assert not thread.is_alive(), "the server did not stop"
