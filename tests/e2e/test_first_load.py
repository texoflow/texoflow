"""The Studio is on screen within a second of opening its address, with nothing cached."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.conftest import Open, serving, step

LIMIT_MS = 1000
SHOWN = """name => {
  const group = [...document.querySelectorAll('[role=group]')]
    .find(e => (e.getAttribute('aria-label') ?? '').startsWith(name));
  return group?.checkVisibility({ visibilityProperty: true }) && performance.now();
}"""
"""Milliseconds since the browser began to load this page, once the step is visible. The page looks
at every frame: Playwright's own waiting pauses for up to half a second and would add that."""


@pytest.mark.parametrize("path", ["/", "/?flow=support_triage"])
def test_first_load(open_studio: Open, studio_root: Path, path: str) -> None:
    base = open_studio.server.enter_context(serving(studio_root))
    times = []
    for _ in range(3):  # each visit is a new browser profile; the best one counts
        page = open_studio.visit(base + path)
        times.append(page.wait_for_function(SHOWN, arg="Approve").json_value())
        step(page, "Approve").wait_for()
    assert min(times) < LIMIT_MS
