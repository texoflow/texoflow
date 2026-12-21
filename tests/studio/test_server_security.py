"""Only this computer's own Studio page may talk to the Studio (PLAN U-5)."""

from __future__ import annotations

import socket
import time
from pathlib import Path

import pytest

from tests.studio.conftest import ORIGIN, PORT, TOKEN, Studio
from texoflow.errors import TexoError
from texoflow.studio.guard import LAUNCH_SECONDS, Guard, new_token
from texoflow.studio.server import HOST, bind, create_app

EVERY_KIND_OF_ROUTE = ["/", "/styleguide", "/assets/app.js", "/api/project", "/api/events", "/nope"]


@pytest.mark.parametrize("path", EVERY_KIND_OF_ROUTE)
@pytest.mark.parametrize("prefix", ["", "/s/wrong", "/s", "/s/", "/S/test-token", "/s/test-toke"])
def test_every_route_needs_the_token(studio: Studio, path: str, prefix: str) -> None:
    answer = studio.client.get(prefix + path)
    assert answer.status_code == 403
    assert TOKEN not in answer.text


def test_the_token_opens_the_page_and_its_files(studio: Studio) -> None:
    assert studio.get("/").status_code == 200
    script = studio.get("/assets/app.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")


@pytest.mark.parametrize(
    "host",
    ["evil.example", f"evil.example:{PORT}", "127.0.0.1", "127.0.0.1:1", f"127.0.0.1.evil:{PORT}"],
)
def test_other_host_names_are_refused(studio: Studio, host: str) -> None:
    """DNS rebinding: a web page's own name pointing at 127.0.0.1."""
    assert studio.get("/api/project", headers={"host": host}).status_code == 403


def test_localhost_is_accepted_with_its_own_origin_only(studio: Studio) -> None:
    host = {"host": f"localhost:{PORT}"}
    assert studio.get("/api/project", headers=host).status_code == 200
    same = {**host, "origin": f"http://localhost:{PORT}"}
    assert studio.get("/api/project", headers=same).status_code == 200
    other = {**host, "origin": ORIGIN}
    assert studio.get("/api/project", headers=other).status_code == 403


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "null", "http://127.0.0.1:1", f"https://127.0.0.1:{PORT}"]
)
def test_other_origins_are_refused_even_with_the_token(studio: Studio, origin: str) -> None:
    assert studio.get("/api/project", headers={"origin": origin}).status_code == 403
    answer = studio.send("POST", "/api/templates/hello", headers={"origin": origin})
    assert answer.status_code == 403
    assert not (studio.root / "workflows" / "hello.flow.yaml").exists()


def test_changes_need_an_origin(studio: Studio) -> None:
    answer = studio.client.post(f"/s/{TOKEN}/api/templates/hello", json={})
    assert answer.status_code == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_requests_the_browser_marks_as_foreign_are_refused(studio: Studio, site: str) -> None:
    assert studio.get("/", headers={"sec-fetch-site": site}).status_code == 403
    assert studio.get("/", headers={"sec-fetch-site": "none"}).status_code == 200


@pytest.mark.parametrize("path", ["/", "/api/project", "/assets/app.js", "/nope"])
def test_every_answer_carries_the_security_headers(studio: Studio, path: str) -> None:
    for answer in (studio.get(path), studio.client.get(path)):
        assert "default-src 'self'" in answer.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in answer.headers["content-security-policy"]
        assert "unsafe" not in answer.headers["content-security-policy"]
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["referrer-policy"] == "same-origin"
        assert answer.headers["cache-control"] == "no-store"
        assert not [h for h in answer.headers if h.startswith("access-control-")]
        assert "set-cookie" not in answer.headers


def test_preflight_requests_get_no_permission(studio: Studio) -> None:
    answer = studio.client.options(
        f"/s/{TOKEN}/api/runs",
        headers={"origin": "https://evil.example", "access-control-request-method": "POST"},
    )
    assert answer.status_code == 403


@pytest.mark.parametrize("kind", ["text/plain", "application/x-www-form-urlencoded"])
def test_changes_must_be_json(studio: Studio, kind: str) -> None:
    answer = studio.client.post(
        f"/s/{TOKEN}/api/templates/hello",
        content="{}",
        headers={"origin": ORIGIN, "content-type": kind},
    )
    assert answer.status_code == 400
    assert not (studio.root / "workflows" / "hello.flow.yaml").exists()


@pytest.mark.parametrize(
    "path",
    ["/../texo.toml", "/%2e%2e/%2e%2e/texo.toml", "/assets/..%2f..%2fproject%2ftexo.toml",
     "/..%5c..%5cproject%5ctexo.toml", "/api/flows/..%2f..%2ftexo", "/api/agents/..%5cwriter"],
)  # fmt: skip
def test_paths_cannot_leave_the_static_or_project_folders(studio: Studio, path: str) -> None:
    answer = studio.get(path)
    assert answer.status_code in {403, 404}
    assert "[providers" not in answer.text


def test_the_launch_link_works_once(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    app = create_app(tmp_path, port=PORT)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    path = app.new_launch_path()
    assert client.get("/open/guess").status_code == 403
    first = client.get(path)
    assert (first.status_code, first.headers["location"]) == (303, f"{app.base}/")
    assert client.get(path).status_code == 403


def test_the_launch_link_ends_after_a_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.testclient import TestClient

    app = create_app(tmp_path, port=PORT)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    path = app.new_launch_path()
    now = time.monotonic()
    monkeypatch.setattr("texoflow.studio.guard.time.monotonic", lambda: now + LAUNCH_SECONDS + 1)
    assert client.get(path).status_code == 403


def test_a_second_use_of_the_launch_link_is_reported(tmp_path: Path) -> None:
    """If another program was quicker than the browser, the owner hears about it."""
    from starlette.testclient import TestClient

    app = create_app(tmp_path, port=PORT)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    reports: list[str] = []
    app.on_reused_launch = lambda: reports.append("reused")
    path = app.new_launch_path()
    client.get("/open/guess")
    client.get(path)
    assert reports == []
    assert client.get(path).status_code == 403
    assert reports == ["reused"]


def test_the_launch_link_checks_the_host(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    app = create_app(tmp_path, port=PORT)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    path = app.new_launch_path()
    assert client.get(path, headers={"host": "evil.example"}).status_code == 403
    assert client.get(path).status_code == 303


def test_tokens_are_long_and_never_repeat() -> None:
    tokens = {new_token() for _ in range(50)}
    assert len(tokens) == 50
    assert min(map(len, tokens)) >= 43


async def test_websockets_are_refused() -> None:
    async def app(scope, receive, send):  # pragma: no cover - must not be reached
        raise AssertionError

    sent = []

    async def send(message):
        sent.append(message)

    await Guard(app, token="t", port=1)({"type": "websocket"}, None, send)
    assert sent == [{"type": "websocket.close", "code": 1008}]


async def test_two_host_headers_are_refused() -> None:
    async def app(scope, receive, send):  # pragma: no cover - must not be reached
        raise AssertionError

    sent = []

    async def send(message):
        sent.append(message)

    host = (b"host", b"127.0.0.1:1")
    scope = {"type": "http", "method": "GET", "path": "/s/t/", "headers": [host, host]}
    await Guard(app, token="t", port=1)(scope, None, send)
    assert sent[0]["status"] == 403


def test_the_server_listens_on_this_computer_only() -> None:
    with bind(0) as sock:
        assert sock.getsockname()[0] == HOST == "127.0.0.1"
        with pytest.raises(TexoError, match="already in use"):
            bind(sock.getsockname()[1])


def test_a_busy_usual_port_falls_back_to_a_free_one(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as busy:
        busy.bind((HOST, 0))
        busy.listen()
        monkeypatch.setattr("texoflow.studio.server.DEFAULT_PORT", busy.getsockname()[1])
        with bind() as sock:
            assert sock.getsockname()[1] not in {0, busy.getsockname()[1]}
