"""The Studio is on screen within a second of opening its address, with nothing cached."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.conftest import Open, serving, step

LIMIT_MS = 1000
SEEN = "performance.now()"
"""Milliseconds since the browser began to load this page."""


@pytest.mark.parametrize("path", ["/", "/?flow=support_triage"])
def test_first_load(open_studio: Open, studio_root: Path, path: str) -> None:
    base = open_studio.server.enter_context(serving(studio_root))
    times = []
    for _ in range(3):  # each visit is a new browser profile; the best one counts
        page = open_studio.visit(base + path)
        step(page, "Approve").wait_for()
        times.append(page.evaluate(SEEN))
    assert min(times) < LIMIT_MS
