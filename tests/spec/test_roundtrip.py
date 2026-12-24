"""Golden files: load → save is byte-identical, and canonical dumps match hand-written files."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FIXTURE_PROJECT
from texoflow.errors import SpecError
from texoflow.spec import (
    AgentSpec,
    FlowSpec,
    Layout,
    dump_model,
    load_agent,
    load_flow,
    load_layout,
    new_document,
    save_layout,
    yamlio,
)
from texoflow.spec.layout import Position
from texoflow.spec.yamlio import atomic_write
from texoflow.studio.workspace import _revision

FLOWS = sorted((FIXTURE_PROJECT / "workflows").glob("*.flow.yaml"))
AGENTS = sorted((FIXTURE_PROJECT / "agents").glob("*.agent.yaml"))
ALL = FLOWS + AGENTS


def _has_comments(path: Path) -> bool:
    return "#" in path.read_text(encoding="utf-8")


def _ids(paths: list[Path]) -> list[str]:
    return [p.name for p in paths]


def _load(path: Path):  # type: ignore[no-untyped-def]
    return load_flow(path) if path.name.endswith(".flow.yaml") else load_agent(path)


def test_golden_files_found() -> None:
    assert len(FLOWS) >= 4
    assert len(AGENTS) >= 5


@pytest.mark.parametrize("path", ALL, ids=_ids(ALL))
def test_round_trip_is_byte_identical(path: Path) -> None:
    original = path.read_bytes()
    assert _load(path).to_text().encode("utf-8") == original


@pytest.mark.parametrize(
    "path",
    [p for p in ALL if not _has_comments(p)],
    ids=_ids([p for p in ALL if not _has_comments(p)]),
)
def test_canonical_dump_matches_hand_written_file(path: Path) -> None:
    assert dump_model(_load(path).model) == path.read_text(encoding="utf-8")


def test_golden_files_include_comments() -> None:
    assert any(_has_comments(p) for p in ALL), "keep at least one golden file with comments"


def test_edit_keeps_comments_and_other_lines(project_copy: Path) -> None:
    path = project_copy / "workflows" / "support_triage.flow.yaml"
    before = path.read_text(encoding="utf-8").splitlines()
    doc = load_flow(path)
    node = doc.model.nodes["classify"]
    assert node.type == "llm"
    assert node.retry is not None
    node.retry.attempts = 3
    doc.save()
    after = path.read_text(encoding="utf-8").splitlines()
    changed = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert changed == [("    retry: {attempts: 2}", "    retry: {attempts: 3}")]


def test_removing_and_adding_keys(project_copy: Path) -> None:
    path = project_copy / "workflows" / "support_triage.flow.yaml"
    doc = load_flow(path)
    doc.model.description = None
    doc.model.permissions.network = ["api.openai.com", "api.anthropic.com"]
    text = doc.to_text()
    assert "description:" not in text.split("nodes:")[0]
    assert "network: [api.openai.com, api.anthropic.com]" in text
    assert "# alias defined in texo.toml" in text
    reloaded = FlowSpec.model_validate(load_flow(path).model.model_dump())
    assert reloaded.name == "support_triage"


def test_new_agent_document_is_canonical(tmp_path: Path) -> None:
    agent = AgentSpec(
        version=1,
        id="reviewer",
        name="Reviewer",
        description="Checks drafts for factual errors.",
        task="List each unsupported claim.",
        model="smart",
    )
    doc = new_document(agent, tmp_path / "agents" / "reviewer.agent.yaml")
    doc.save()
    text = doc.path.read_text(encoding="utf-8")
    assert text == (
        "version: 1\n"
        "id: reviewer\n"
        "name: Reviewer\n"
        "description: Checks drafts for factual errors.\n"
        "task: List each unsupported claim.\n"
        "model: smart\n"
    )
    assert load_agent(doc.path).model == agent


def test_files_are_written_with_lf(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    atomic_write(target, "one\ntwo\n")
    assert target.read_bytes() == b"one\ntwo\n"


def test_failed_write_leaves_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "flow.yaml"
    target.write_text("original\n", encoding="utf-8")

    def boom(self: Path, other: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        atomic_write(target, "new\n")
    assert target.read_text(encoding="utf-8") == "original\n"
    assert [p.name for p in tmp_path.iterdir()] == ["flow.yaml"]


def _busy(times: int, action: Callable[..., Any]) -> Callable[..., Any]:
    """``action``, refused a few times, as on Windows while another program has the file."""
    left = iter(range(times))

    def call(*args: Any, **kwargs: Any) -> Any:
        if next(left, None) is not None:
            raise PermissionError(13, "Access is denied")
        return action(*args, **kwargs)

    return call


def test_a_file_that_is_busy_for_a_moment_is_saved_and_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "flow.yaml"
    monkeypatch.setattr(yamlio, "FILES_CAN_BE_BUSY", True)
    monkeypatch.setattr(Path, "replace", _busy(3, Path.replace))
    atomic_write(target, "new\n")
    monkeypatch.setattr(Path, "read_text", _busy(3, Path.read_text))
    assert yamlio.read_text(target) == "new\n"
    # Without its revision, the Studio would say that somebody else changed the file.
    revision = _revision(target)
    monkeypatch.setattr(Path, "read_bytes", _busy(3, Path.read_bytes))
    assert _revision(target) == revision != ""


def test_a_file_that_stays_busy_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "flow.yaml"
    target.write_text("original\n", encoding="utf-8")
    monkeypatch.setattr(yamlio, "FILES_CAN_BE_BUSY", True)
    monkeypatch.setattr(yamlio, "BUSY_WRITE_S", 0.05)
    monkeypatch.setattr(Path, "replace", _busy(10_000, Path.replace))
    with pytest.raises(SpecError, match="open in another program") as exc:
        atomic_write(target, "new\n")
    assert "save again" in exc.value.fix
    assert target.read_text(encoding="utf-8") == "original\n"
    assert [p.name for p in tmp_path.iterdir()] == ["flow.yaml"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace an open file")
def test_a_file_that_is_being_read_can_be_saved(tmp_path: Path) -> None:
    target = tmp_path / "flow.yaml"
    target.write_text("original\n", encoding="utf-8")
    with target.open(encoding="utf-8") as reader:
        closing = threading.Timer(0.2, reader.close)
        closing.start()
        atomic_write(target, "new\n")
        closing.join()
    assert target.read_text(encoding="utf-8") == "new\n"


def test_layout_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "flow.layout.json"
    assert load_layout(path) == Layout()
    layout = Layout(positions={"classify": Position(x=10, y=20.5)})
    save_layout(layout, path)
    assert load_layout(path) == layout
    assert path.read_text(encoding="utf-8").endswith("}\n")


def test_bad_layout_has_a_fix(tmp_path: Path) -> None:
    path = tmp_path / "flow.layout.json"
    path.write_text('{"positions": {"a": {"x": "left"}}}', encoding="utf-8")
    with pytest.raises(SpecError, match="Layout file is not valid") as exc:
        load_layout(path)
    assert "Delete the file" in exc.value.fix
