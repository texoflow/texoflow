"""A run that an older version paused can be approved with this one.

``tests/fixtures/paused_in_0_2_0`` holds a project and its history as Texo Flow 0.2.0 from PyPI
left them. A paused run only continues while its fingerprint is the same, and the fingerprint is
made of the settings. So a setting that is added later must leave it alone while nobody uses it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from texoflow import load
from texoflow.errors import RunError
from texoflow.providers import FakeProvider

PAUSED = Path(__file__).parents[1] / "fixtures" / "paused_in_0_2_0"
RUN = "3b41b58135e740cbbf384d4095f0b0b7"
FINGERPRINT = "a1775572fd5a94ee9b4bc5c8a8f0938a7c071692bba960dfa9b401f6cedbcb72"


@pytest.fixture
def old_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    shutil.copytree(PAUSED, root)
    (root / ".texo").mkdir()
    (root / "runs.sqlite").rename(root / ".texo" / "runs.sqlite")
    return root


def test_a_run_paused_in_0_2_0_goes_on(old_project: Path) -> None:
    fake = FakeProvider([])  # nothing is asked again
    flow = load(old_project / "workflows" / "answer.flow.yaml", provider=fake)
    assert flow.fingerprint == FINGERPRINT
    result = flow.resume(RUN, approved=True).raise_for_status()
    assert result.outputs == {"reply": "The answer."}
    assert fake.calls == []


def test_it_does_not_go_on_after_a_change(old_project: Path) -> None:
    settings = old_project / "texo.toml"
    settings.write_text(
        settings.read_text(encoding="utf-8").replace("timeout_s = 60", "timeout_s = 61"),
        encoding="utf-8",
    )
    flow = load(old_project / "workflows" / "answer.flow.yaml", provider=FakeProvider([]))
    with pytest.raises(RunError, match="changed"):
        flow.resume(RUN, approved=True)
