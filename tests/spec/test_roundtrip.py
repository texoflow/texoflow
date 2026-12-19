"""Golden files: load → save is byte-identical, and canonical dumps match hand-written files."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import FIXTURE_PROJECT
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
)
from texoflow.spec.layout import Position
from texoflow.spec.yamlio import atomic_write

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


def test_layout_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "flow.layout.json"
    assert load_layout(path) == Layout()
    layout = Layout(positions={"classify": Position(x=10, y=20.5)})
    save_layout(layout, path)
    assert load_layout(path) == layout
    assert path.read_text(encoding="utf-8").endswith("}\n")


def test_bad_layout_has_a_fix(tmp_path: Path) -> None:
    from texoflow.errors import SpecError

    path = tmp_path / "flow.layout.json"
    path.write_text('{"positions": {"a": {"x": "left"}}}', encoding="utf-8")
    with pytest.raises(SpecError, match="Layout file is not valid") as exc:
        load_layout(path)
    assert "Delete the file" in exc.value.fix
