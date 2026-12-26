"""The full list of routes. Adding one means deciding that it is safe."""

from __future__ import annotations

from pathlib import Path

from starlette.routing import Mount, Route

from texoflow.studio.server import create_app

EXPECTED = {
    "GET /",
    "GET /styleguide",
    "GET /api/project",
    "GET /api/schema/{kind}",
    "GET /api/flows",
    "GET /api/flows/{name}",
    "PUT /api/flows/{name}",
    "PUT /api/flows/{name}/layout",
    "POST /api/check/flow",
    "GET /api/flows/{name}/runs",
    "GET /api/flows/{name}/export/{target}",
    "POST /api/flows/{name}/export/{target}",
    "GET /api/agents",
    "GET /api/agents/{name}",
    "PUT /api/agents/{name}",
    "POST /api/agents/{name}/try",
    "POST /api/drafts/agent",
    "GET /api/templates",
    "POST /api/templates/{name}",
    "GET /api/advice",
    "POST /api/advice",
    "POST /api/runs",
    "GET /api/runs/{run_id}",
    "POST /api/runs/{run_id}/resume",
    "POST /api/runs/{run_id}/stop",
    "GET /api/events",
    "files /",
}


def test_route_inventory(tmp_path: Path, static: Path) -> None:
    found = set()
    for route in create_app(tmp_path, port=1, static=static).app.routes:
        if isinstance(route, Mount):
            found.add(f"files {route.path or '/'}")
        else:
            assert isinstance(route, Route)
            found |= {f"{m} {route.path}" for m in route.methods - {"HEAD"}}
    assert found == EXPECTED


def test_without_a_build_the_page_says_how_to_make_one(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    app = create_app(tmp_path, port=1, token="t", static=tmp_path / "missing")
    answer = TestClient(app, base_url="http://127.0.0.1:1").get("/s/t/")
    assert answer.status_code == 503
    assert "npm run build" in answer.text
