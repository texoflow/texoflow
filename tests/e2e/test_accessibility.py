"""axe-core on every kind of screen, in both themes (WCAG 2.2 A and AA rules)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, PacedProvider
from tests.e2e.test_screens import ANSWERS, start_run
from texoflow.cli.scaffold import init_project

AXE = Path(__file__).parents[2] / "frontend" / "node_modules" / "axe-core" / "axe.min.js"
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]


@pytest.fixture(params=["light", "dark"])
def scheme(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def check(page: Page) -> None:
    # evaluate() is not subject to the page's CSP, so the policy stays as users have it.
    page.evaluate(AXE.read_text(encoding="utf-8"))
    result: dict[str, Any] = page.evaluate(
        "tags => axe.run({runOnly: {type: 'tag', values: tags}})", RULES
    )
    found = [
        f"{v['id']}: {v['help']}: {n['target']} {n['any'][0]['message'] if n['any'] else ''}"
        for v in result["violations"]
        for n in v["nodes"]
    ]
    assert result["passes"], "axe checked nothing"
    assert found == []


def test_empty_project(open_studio: Open, tmp_path: Path, scheme: str) -> None:
    init_project(tmp_path / "shop", None)
    page = open_studio(tmp_path / "shop", scheme=scheme)
    expect(page.get_by_role("heading", name="No workflows yet")).to_be_visible()
    check(page)


def test_canvas_and_outline(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    page.get_by_role("group", name="Plan").click()
    check(page)
    page.get_by_role("tab", name="Steps").click()
    page.get_by_role("radio", name="Outline").check(force=True)
    check(page)
    page.get_by_role("tab", name="Templates").click()
    page.get_by_role("button", name="Hide inspector").click()
    check(page)


def test_errors(open_studio: Open, studio_root: Path, scheme: str) -> None:
    file = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("model: smart", "model: smrt", 1), encoding="utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    expect(page.get_by_role("button", name="1 error")).to_be_visible()
    check(page)


def test_run(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(
        studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief", scheme=scheme
    )
    start_run(page)
    approve = page.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_be_enabled()
    check(page)
    approve.click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    check(page)


def test_styleguide(open_studio: Open, studio_root: Path) -> None:
    check(open_studio(studio_root, path="/styleguide"))
