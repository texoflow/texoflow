"""C-1: ``texo run`` with inputs, replay, pause and resume, and JSON output."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.cli.commands import parse_inputs
from texoflow.errors import TexoError
from texoflow.spec import FieldSpec

TICKET = (
    "Hi, I was charged twice for my March invoice (INV-2041). Can you refund the second "
    "charge? Thanks, Priya"
)
REC = "workflows/support_triage.recording.json"


@pytest.fixture
def triage(texo: Texo, workdir: Path) -> Path:
    assert texo("init", "--template", "support_triage").exit_code == 0
    return workdir


def test_run_pauses_then_resumes_with_approval(texo: Texo, triage: Path) -> None:
    first = texo("run", "support_triage", "-i", f"ticket={TICKET}", "--replay", REC)
    assert first.exit_code == 3, first.stderr
    match = re.search(r"--resume ([0-9a-f]+) --approve", first.stdout)
    assert match, first.stdout
    second = texo("run", "support_triage", "--resume", match.group(1), "--approve", "--replay", REC)
    assert second.exit_code == 0, second.stderr
    assert "completed  support_triage" in second.stdout
    assert "reply: Hi Priya" in second.stdout


def test_run_by_path_with_json_output(texo: Texo, triage: Path) -> None:
    first = texo(
        "run",
        "workflows/support_triage.flow.yaml",
        "-i",
        f"ticket={TICKET}",
        "--replay",
        REC,
        "--json",
    )
    assert first.exit_code == 3, first.stderr
    paused = json.loads(first.stdout)
    assert paused["status"] == "paused"
    assert paused["pending"][0]["value"]  # what an approval would let through
    result = texo(
        "run",
        "support_triage",
        "--resume",
        paused["run_id"],
        "--reject",
        "--replay",
        REC,
        "--json",
    )
    data = json.loads(result.stdout)
    assert data["status"] == "rejected"
    assert result.exit_code == 1


def test_run_with_an_input_file(texo: Texo, triage: Path) -> None:
    (triage / "in.json").write_text(json.dumps({"ticket": TICKET}), encoding="utf-8")
    result = texo("run", "support_triage", "--input-file", "in.json", "--replay", REC)
    assert result.exit_code == 3, result.stderr


@pytest.mark.parametrize("flag", ["--approve", "--reject"])
def test_an_answer_needs_a_paused_run(texo: Texo, triage: Path, flag: str) -> None:
    # Approving in advance would let a step through before anyone saw what it does.
    result = texo("run", "support_triage", "-i", f"ticket={TICKET}", "--replay", REC, flag)
    assert result.exit_code == 1
    assert "--resume" in result.stderr


def test_unknown_workflow_lists_the_known_ones(texo: Texo, triage: Path) -> None:
    result = texo("run", "nope")
    assert result.exit_code == 1
    assert "There is no workflow named 'nope'" in result.stderr
    assert "Workflows here: support_triage." in result.stderr


def test_run_without_a_project(texo: Texo) -> None:
    result = texo("run", "anything")
    assert result.exit_code == 1
    assert "No texo.toml found" in result.stderr
    assert "Run 'texo init'" in result.stderr


def test_run_needs_a_name(texo: Texo) -> None:
    result = texo("run")
    assert result.exit_code == 1
    assert "Name the workflow to run." in result.stderr


def test_replay_of_a_changed_prompt_fails_clearly(texo: Texo, triage: Path) -> None:
    result = texo("run", "support_triage", "-i", "ticket=something else", "--replay", REC)
    assert result.exit_code == 1
    assert "No recorded response for this request" in result.stderr


def test_parse_inputs_types() -> None:
    fields = {
        "text": FieldSpec(type="string"),
        "n": FieldSpec(type="integer"),
        "tags": FieldSpec(type="array"),
    }
    values = parse_inputs(["text=10", "n=10", 'tags=["a"]', "extra=x=y"], fields)
    assert values == {"text": "10", "n": 10, "tags": ["a"], "extra": "x=y"}


@pytest.mark.parametrize(
    ("pair", "message"),
    [("noequals", "is not name=value"), ("n=ten", "Input 'n' has type integer")],
)
def test_parse_inputs_errors(pair: str, message: str) -> None:
    with pytest.raises(TexoError, match=message):
        parse_inputs([pair], {"n": FieldSpec(type="integer")})


def test_bad_input_file(tmp_path: Path) -> None:
    file = tmp_path / "in.json"
    file.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(TexoError, match="does not hold a JSON object"):
        parse_inputs([], {}, file)
