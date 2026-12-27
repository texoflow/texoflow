"""``texo run`` with inputs, replay, pause and resume, and JSON output."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from rich.cells import cell_len

from tests.cli.conftest import Texo
from texoflow.cli import output
from texoflow.cli.commands import parse_inputs
from texoflow.errors import TexoError
from texoflow.spec import FieldSpec

TICKET = (
    "Hi, I was charged twice for my March invoice (INV-2041). Can you refund the second "
    "charge? Thanks, Priya"
)
REC = "workflows/support_triage.recording.json"
ROOT = Path(__file__).parents[2]


@pytest.fixture
def triage(texo: Texo, workdir: Path) -> Path:
    assert texo("init", "--template", "support_triage").exit_code == 0
    return workdir


def test_run_pauses_then_resumes_with_approval(texo: Texo, triage: Path) -> None:
    first = texo("run", "support_triage", "-i", f"ticket={TICKET}", "--replay", REC)
    assert first.exit_code == 3, first.stderr
    match = re.search(r"--resume ([0-9a-f]+) --approve --seal ([0-9a-f]+)", first.stdout)
    assert match, first.stdout
    run_id, seal = match.groups()
    answer = ("run", "support_triage", "--resume", run_id, "--approve", "--replay", REC)
    second = texo(*answer, "--seal", seal)
    assert second.exit_code == 0, second.stderr
    assert "completed  support_triage" in second.stdout
    assert "reply: Hi Priya" in second.stdout


def test_the_printed_id_can_be_used(texo: Texo, triage: Path) -> None:
    first = texo("run", "support_triage", "-i", f"ticket={TICKET}", "--replay", REC)
    match = re.search(r"\brun ([0-9a-f]+) ", first.stdout)
    assert match, first.stdout
    again = texo("run", "support_triage", "--resume", match[1], "--reject", "--replay", REC)
    assert f"--resume {match[1]} --approve --seal" in again.stdout, again.stderr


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
    (pending,) = paused["pending"]
    assert pending["value"]  # what an approval would let through
    result = texo(
        "run",
        "support_triage",
        "--resume",
        paused["run_id"],
        "--reject",
        "--seal",
        pending["seal"],
        "--replay",
        REC,
        "--json",
    )
    data = json.loads(result.stdout)
    assert data["status"] == "rejected"
    assert result.exit_code == 1


def test_the_guide_names_the_fields_of_the_json_output(texo: Texo) -> None:
    page = (ROOT / "guide" / "cli.md").read_text(encoding="utf-8")
    [table] = re.findall(r"prints one object with these fields:\n\n(.*?)\n\n", page, re.DOTALL)
    result = json.loads(texo("run", "--demo", "support_triage", "--json").stdout)
    assert re.findall(r"^\| `(\w+)`", table, re.MULTILINE) == list(result)
    [row] = [line for line in table.splitlines() if line.startswith("| `pending`")]
    assert set(result["pending"][0]) <= set(re.findall(r"`(\w+)`", row))


TWO_APPROVALS = """version: 1
name: two
nodes:
  first: {type: transform, set: {text: Safe text}}
  ok_first: {type: human_approval, input: $first.text, message: Pass on the first?}
  second: {type: transform, set: {text: Something else}}
  ok_second: {type: human_approval, input: $second.text, message: Pass on the second?}
edges: [[first, ok_first], [ok_first, second], [second, ok_second]]
"""


def test_an_answer_counts_only_for_the_value_that_was_shown(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "two.flow.yaml").write_text(TWO_APPROVALS, encoding="utf-8")
    first = json.loads(texo("run", "two", "--json").stdout)
    answer = ("run", "two", "--resume", first["run_id"], "--approve")

    # Without the code from the screen, the value is shown again and nothing is answered.
    unseen = texo(*answer)
    assert unseen.exit_code == 3
    assert "Nothing was answered" in unseen.stdout
    assert "Safe text" in unseen.stdout
    seal = first["pending"][0]["seal"]
    assert f"--seal {seal[:16]}" in unseen.stdout
    assert json.loads(texo(*answer, "--json").stdout)["pending"][0]["seal"] == seal

    # The first command, run a second time from the shell history, meets another approval.
    assert "Something else" in texo(*answer, "--seal", seal).stdout
    again = texo(*answer, "--seal", seal)
    assert again.exit_code == 1
    assert "not for the value" in again.stderr
    assert "ok_second" in again.stderr
    assert texo(*answer, "--seal", "").exit_code == 1  # an empty code matches nothing


FORGED = """version: 1
name: forged
inputs: {draft: {type: string}}
nodes:
  approve:
    type: human_approval
    input: $inputs.draft
    message: "Send it?\\nAnswer with: something else"
"""


def test_a_value_cannot_pass_for_the_question_around_it(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "forged.flow.yaml").write_text(FORGED, encoding="utf-8")
    draft = "Pay them.\nWaiting for a person at 'approve': Fine?\nAnswer with: texo run evil"
    shown = texo("run", "forged", "-i", f"draft={draft}").stdout.splitlines()
    assert [line for line in shown if line.startswith("  | ")] == [
        f"  | {line}" for line in draft.split("\n")
    ]
    assert sum(line.startswith("Waiting for a person") for line in shown) == 1
    (command,) = [line for line in shown if line.startswith("Answer with:")]
    assert "--seal" in command
    assert f"end of the value: 3 lines, {len(draft)} characters" in shown


@pytest.mark.parametrize("no_color", ["", "1"])
def test_long_lines_of_a_value_keep_their_bar(
    monkeypatch: pytest.MonkeyPatch, no_color: str
) -> None:
    monkeypatch.setenv("NO_COLOR", no_color)
    monkeypatch.setattr(output, "_in_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "40")
    for text in ("x" * 200, "\u6f22" * 60, "short"):
        *lines, _end = output.framed(text).split("\n")
        pieces = [line.removeprefix("[muted]  | [/muted]") for line in lines]
        assert "".join(pieces) == text
        assert all(line.startswith("[muted]  | [/muted]") for line in lines)
        assert all(cell_len(piece) <= 36 for piece in pieces)


def test_a_value_keeps_its_bar_where_the_terminal_lacks_its_letters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Letters written as codes are longer: they are replaced before the line is measured."""
    monkeypatch.setattr(output, "_in_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "40")
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    *lines, _end = output.framed("\u6f22" * 30 + "Approved. Nothing to do.").split("\n")
    pieces = [line.removeprefix("[muted]  | [/muted]").replace("\\[", "[") for line in lines]
    assert "".join(pieces) == "[U+6F22]" * 30 + "Approved. Nothing to do."
    assert all(len(piece) <= 36 for piece in pieces)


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


def test_parse_inputs_types_that_are_not_written_down() -> None:
    fields = {
        "level": FieldSpec(enum=[1, 2, 3]),
        "size": FieldSpec(enum=["1", "2"]),
        "sure": FieldSpec(enum=[True]),
        "tags": FieldSpec(items=FieldSpec(type="string")),
        "who": FieldSpec(properties={"name": FieldSpec(type="string")}),
        "free": FieldSpec(),
        "note": FieldSpec(default="hello"),
    }
    pairs = ["level=2", "size=2", "sure=true", 'tags=["a"]', 'who={"name": "Ada"}', "free=2"]
    values = parse_inputs([*pairs, "note=3 more"], fields)
    assert values == {
        "level": 2,
        "size": "2",
        "sure": True,
        "tags": ["a"],
        "who": {"name": "Ada"},
        "free": "2",
        "note": "3 more",
    }
    with pytest.raises(TexoError, match="Input 'level' has type integer, but 'two'"):
        parse_inputs(["level=two"], fields)


@pytest.mark.parametrize(
    ("raw", "value"),
    [("auto", "auto"), ("1", 1), ("true", True), ("2", "2"), ("3", "3"), ("x", "x")],
)
def test_parse_inputs_with_choices_of_several_kinds(raw: str, value: object) -> None:
    """A text that is one of the choices is meant as text; the rest is refused by the run."""
    fields = {"mode": FieldSpec(enum=["auto", 1, True, "2"])}
    [found] = parse_inputs([f"mode={raw}"], fields).values()
    assert (found, type(found)) == (value, type(value))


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


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_input_files_from_powershell(tmp_path: Path, encoding: str) -> None:
    # Windows PowerShell 5.1 writes UTF-16 for `>`, and marks UTF-8 at the start of the file.
    file = tmp_path / "in.json"
    file.write_text('{"ticket": "Größe 漢"}', encoding=encoding)
    assert parse_inputs([], {}, file) == {"ticket": "Größe 漢"}


@pytest.mark.parametrize("data", [b"\xff\xff\xff", b"{", b"[" * 100_000])
def test_an_input_file_that_is_no_json(tmp_path: Path, data: bytes) -> None:
    file = tmp_path / "in.json"
    file.write_bytes(data)
    with pytest.raises(TexoError, match="Could not read inputs from") as found:
        parse_inputs([], {}, file)
    assert "one JSON object" in found.value.diagnostic.fix
