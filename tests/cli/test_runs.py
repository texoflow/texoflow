"""``texo runs``: the saved runs of a project, listed, shown and deleted."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.errors import RunError
from texoflow.runtime.checkpoints import STALE_AFTER_S, NodeRecord, RunRecord, SqliteStore

FLOW = """version: 1
name: greeting_cards
inputs: {who: {type: string}}
outputs: {card: {type: string, from: $write.text}}
nodes:
  write: {type: transform, input: {who: $inputs.who}, template: "Hello {{ who }}"}
"""
ASKS = """version: 1
name: asks
nodes:
  write: {type: transform, set: {text: Safe text}}
  ok: {type: human_approval, input: $write.text, message: Send it?}
edges: [[write, ok]]
"""
DAY = 86_400


@pytest.fixture
def project(texo: Texo, workdir: Path) -> Path:
    texo("init", "--bare")
    (workdir / "workflows" / "cards.flow.yaml").write_text(FLOW, encoding="utf-8")
    (workdir / "workflows" / "asks.flow.yaml").write_text(ASKS, encoding="utf-8")
    return workdir


def started(texo: Texo, *args: str) -> str:
    return str(json.loads(texo("run", *args, "--json").stdout)["run_id"])


def store(project: Path) -> SqliteStore:
    return SqliteStore(project / ".texo" / "runs.sqlite")


def age(project: Path, run_id: str, days: float) -> None:
    then = time.time() - days * DAY
    with closing(sqlite3.connect(project / ".texo" / "runs.sqlite")) as conn, conn:
        conn.execute(
            "UPDATE runs SET started = ?, updated = ? WHERE run_id = ?", (then, then, run_id)
        )


def test_looking_makes_no_history(texo: Texo, project: Path) -> None:
    assert "No runs yet. Start one with: texo run" in texo("runs", "list").stdout
    assert json.loads(texo("runs", "list", "--json").stdout) == {"runs": []}
    assert texo("runs", "show", "ab" * 16).exit_code == 1
    assert "No runs that old" in texo("runs", "rm", "--older-than", "1h").stdout
    assert not (project / ".texo").exists()


def test_the_latest_runs_come_first(texo: Texo, project: Path) -> None:
    first = started(texo, "cards", "-i", "who=Ada")
    second = started(texo, "asks")
    age(project, first, 1)
    lines = texo("runs", "list").stdout.splitlines()
    assert lines[0].split() == ["run", "workflow", "status", "started", "cost"]
    assert [line.split()[0] for line in lines[1:]] == [second, first]
    assert "paused" in lines[1]
    # By the name of the file, though the runs are saved under the name in it.
    assert [r["run_id"] for r in listed(texo, "cards")] == [first]
    assert [r["run_id"] for r in listed(texo, "-n", "1")] == [second]
    assert "No runs of 'other' yet" in texo("runs", "list", "other").stdout


def listed(texo: Texo, *args: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = json.loads(texo("runs", "list", *args, "--json").stdout)["runs"]
    return found


def test_a_run_with_its_steps(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", f"who={'Ada ' * 40}")
    shown = texo("runs", "show", run_id).stdout
    assert f"completed  greeting_cards  run {run_id}" in shown
    [step] = [line for line in shown.splitlines() if line.startswith("write")]
    assert step.endswith("Ada ...")  # shortened; the outputs are whole
    assert f"card: Hello {'Ada ' * 40}".strip() in shown
    data = json.loads(texo("runs", "show", run_id, "--json").stdout)
    assert data["inputs"] == {"who": "Ada " * 40}
    assert data["steps"][0]["node_id"] == "write"
    assert data["steps"][0]["output"]["text"].startswith("Hello Ada")


def test_a_waiting_run_says_how_to_go_on(texo: Texo, project: Path) -> None:
    waiting = started(texo, "asks")
    shown = texo("runs", "show", waiting).stdout
    assert f"It waits for an answer. See it with: texo run asks --resume {waiting}" in shown
    assert "Safe text" in texo("run", "asks", "--resume", waiting).stdout


def test_a_failed_run_names_the_file_to_go_on_with(texo: Texo, project: Path) -> None:
    bad = FLOW.replace("template:", "timeout_s: 5, template:").replace("{{ who }}", "{{ who.x.y }}")
    (project / "workflows" / "cards.flow.yaml").write_text(bad, encoding="utf-8")
    failed = json.loads(texo("run", "cards", "-i", "who=Ada", "--json").stdout)
    if failed["status"] != "failed":
        pytest.fail("the workflow should fail")
    shown = texo("runs", "show", failed["run_id"]).stdout
    assert f"Continue with: texo run cards --resume {failed['run_id']}" in shown
    assert failed["error"].splitlines()[0] in shown


def test_a_value_that_looks_like_a_key_is_not_shown(texo: Texo, project: Path) -> None:
    """Also not the half of it that would be left of a shortened result."""
    key = "sk-ant-api03-" + "Zz9" * 20
    now = time.time()
    run = RunRecord("ab" * 16, "asks", "f", "completed", {"k": key}, started=now, updated=now)
    store(project).start(run)
    store(project).save_node(
        run.run_id, NodeRecord("s", "completed", {"text": f"{'x' * 20} {key}"})
    )
    for extra in ([], ["--json"]):
        shown = texo("runs", "show", run.run_id, *extra).stdout
        assert "xxx" in shown
        assert "Zz9Zz9" not in shown


def test_deleting_by_id(texo: Texo, project: Path) -> None:
    gone, kept = started(texo, "cards", "-i", "who=Ada"), started(texo, "cards", "-i", "who=Bo")
    assert "Deleted 1 run." in texo("runs", "rm", gone).stdout
    assert [r["run_id"] for r in listed(texo)] == [kept]
    for args in (("runs", "show", gone), ("runs", "rm", gone), ("run", "cards", "--resume", gone)):
        result = texo(*args)
        assert result.exit_code == 1
        assert f"There is no run {gone}" in result.stderr
    # Nothing of it is left in the file either.
    saved = b"".join(p.read_bytes() for p in (project / ".texo").glob("runs.sqlite*"))
    assert b"Hello Bo" in saved
    assert b"Hello Ada" not in saved


def test_deleting_by_age_keeps_what_waits(texo: Texo, project: Path) -> None:
    old, new = started(texo, "cards", "-i", "who=Ada"), started(texo, "cards", "-i", "who=Bo")
    waiting = started(texo, "asks")
    for run_id in (old, waiting):
        age(project, run_id, 40)
    asked = texo("runs", "rm", "--older-than", "30d")
    assert asked.exit_code == 1
    assert "Nothing was deleted. Without a terminal, add --yes." in asked.stdout
    assert len(listed(texo)) == 3
    assert "Deleted 1 run." in texo("runs", "rm", "--older-than", "30d", "--yes").stdout
    assert {r["run_id"] for r in listed(texo)} == {new, waiting}


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ([], "It is not clear which runs"),
        (["ab" * 16, "--older-than", "3d"], "It is not clear which runs"),
        (["--older-than", "3"], "'3' is not an age"),
        (["--older-than", "3 days"], "is not an age"),
        (["abc"], "'abc' is not a run id"),
    ],
)
def test_unclear_deletions(texo: Texo, project: Path, args: list[str], said: str) -> None:
    started(texo, "cards", "-i", "who=Ada")
    result = texo("runs", "rm", *args)
    assert result.exit_code == 1
    assert said in result.stderr
    assert len(listed(texo)) == 1


def test_a_run_at_work_is_not_deleted(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", "who=Ada")
    record = store(project).get(run_id)
    assert record is not None
    record.status = "running"
    store(project).update(record)
    result = texo("runs", "rm", run_id)
    assert result.exit_code == 1
    assert "is at work" in result.stderr
    assert store(project).ended_before(time.time() - STALE_AFTER_S) == []
    age(project, run_id, 1)  # its program must have died
    assert texo("runs", "rm", run_id).exit_code == 0


def test_what_a_deleted_run_cost_still_counts_today(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", "who=Ada")
    history = store(project)
    history.save_spend(run_id, 0.75)
    assert history.remove([run_id, "cd" * 16]) == 1
    assert history.spent_since(time.time() - 60) == 0.75
    # It hung for long, and goes on now: it may spend, but not bring its data back.
    history.save_spend(run_id, 1.0)
    history.update(RunRecord(run_id, "cards", "f", "completed", {"who": "Ada"}))
    with pytest.raises(RunError, match="was deleted while it was at work"):
        history.save_node(run_id, NodeRecord("write", "completed", "Hello Ada"))
    assert history.spent_since(time.time() - 60) == 1.0
    assert (history.get(run_id), history.nodes(run_id), history.recent()) == (None, {}, [])
    age(project, run_id, 3)
    history.remove([])
    with closing(sqlite3.connect(history.path)) as conn:
        assert conn.execute("SELECT count(*) FROM runs").fetchone() == (0,)


def test_warnings_are_shown_with_the_run(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", "who=Ada")
    said = "The answer was cut off. Its key was sk-" + "a1" * 20
    record = NodeRecord("write", "completed", "Hello", meta={"warnings": [said]})
    store(project).save_node(run_id, record)
    shown = " ".join(texo("runs", "show", run_id).stdout.split())
    assert "warning" in shown
    assert "write: The answer was cut off." in shown
    assert "a1a1" not in shown


@pytest.mark.parametrize(
    "value", ["密钥sk-abcdefghij1234567890abcd", "üsk-abcdefghij1234567890abcd"]
)
def test_json_masks_a_key_next_to_any_letter(texo: Texo, project: Path, value: str) -> None:
    run_id = started(texo, "cards", "-i", f"who={value}")
    shown = texo("runs", "show", run_id, "--json").stdout
    assert "abcdefghij1234567890" not in shown
    assert "[redacted]" in json.loads(shown)["inputs"]["who"]


def test_json_with_a_private_key_in_pieces(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", "who=x")
    pieces = {"a": "-----BEGIN RSA PRIVATE KEY-----\nMII", "b": ["-----END RSA PRIVATE KEY-----"]}
    store(project).save_node(run_id, NodeRecord(node_id="write", status="completed", output=pieces))
    assert json.loads(texo("runs", "show", run_id, "--json").stdout)["steps"]


def test_a_mistake_in_one_id_deletes_nothing(texo: Texo, project: Path) -> None:
    run_id = started(texo, "cards", "-i", "who=x")
    assert texo("runs", "rm", run_id, "f" * 32).exit_code == 1
    assert len(listed(texo)) == 1
    assert texo("runs", "rm", run_id, run_id).exit_code == 0
    assert listed(texo) == []


def test_runs_of_a_workflow_given_by_path(texo: Texo, project: Path) -> None:
    started(texo, "cards", "-i", "who=x")
    assert len(listed(texo, "workflows/cards.flow.yaml")) == 1


def test_a_workflow_run_by_path_is_continued_by_path(
    texo: Texo, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    monkeypatch.chdir(elsewhere)
    path = (project / "workflows" / "asks.flow.yaml").as_posix()
    result = texo("run", path)
    assert f"{path} --resume" in " ".join(result.output.split())


def test_a_demo_names_the_options_it_does_not_take(texo: Texo, project: Path) -> None:
    result = texo("run", "--demo", "--resume", "x")
    assert result.exit_code == 1
    assert "--resume" in result.output


def test_a_file_that_cannot_be_written_is_no_bug(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, *_: object, **__: object) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_text", refuse)
    result = texo("init", "new")
    assert result.exit_code == 1
    assert "could not be used" in result.output
    assert "report" not in result.output
