"""Lint, recorded tests, doctor, export and the Studio know about the tools of servers."""

from __future__ import annotations

import pytest

from texoflow import load
from texoflow.cli import commands
from texoflow.cli.doctor import doctor
from texoflow.compile import compile_document
from texoflow.errors import TexoError
from texoflow.mcp.lock import LOCK_NAME, Lock, write_lock
from texoflow.spec.yamlio import load_flow
from texoflow.studio.workspace import Workspace

from .test_client import PROVIDER, STEP


def lint(notes, text=None, **options):
    path = notes.root / "workflows" / "notes.flow.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text or STEP.format(more="", node=""), encoding="utf-8")
    return compile_document(load_flow(path), notes.project())


def codes(result):
    return [d.code for d in result.diagnostics]


def test_lint_reads_the_lock_and_starts_nothing(notes):
    result = lint(notes)
    assert codes(result) == []
    assert result.plan is not None
    assert notes.log() == []


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("{{name: $inputs.name}}", "{{}}", "missing_input"),
        ("{{name: $inputs.name}}", "{{name: a, nmae: b}}", "unknown_input"),
        ("$read.data}}", "$read.dta}}", "unknown_field"),
    ],
)
def test_lint_checks_the_names(notes, old, new, code):
    assert old in STEP
    assert code in codes(lint(notes, STEP.replace(old, new).format(more="", node="")))


def test_lint_says_when_the_lock_is_missing_or_broken(notes):
    (notes.root / LOCK_NAME).write_text("{}", encoding="utf-8")
    assert codes(lint(notes)) == ["mcp_lock"]
    write_lock(notes.root, Lock())
    [problem] = lint(notes).diagnostics
    assert "texo mcp trust notes" in problem.fix


def test_lint_looks_at_what_the_server_is_given(notes):
    notes.write(server='env = { NOTES_KEY = "secret:notes", WHERE = "{project}" }')
    assert codes(lint(notes)) == ["mcp_whole_project", "undeclared_secret"]


AGENT = """\
version: 1
name: reader
permissions: {secrets: [notes]}
nodes:
  read:
    type: agent
    agent: {name: R, description: Reads., task: Read., model: "openai:x", tools: [read_note]}
outputs: {text: {from: $read.text}}
"""


def test_lint_looks_at_the_permissions_of_an_agent(notes):
    notes.write(
        server='env = { NOTES_KEY = "secret:notes" }',
        tool="outbound = false",
        extra=PROVIDER,
    )
    [problem] = lint(notes, AGENT).diagnostics
    assert problem.code == "agent_permissions"
    assert "secrets: [notes]" in problem.fix


def test_the_labels_count_for_the_lethal_trifecta(notes):
    """Strict labels: one agent would read private data, read untrusted text and send it out."""
    notes.write(tool="", extra=PROVIDER)
    result = lint(notes, AGENT.replace("permissions: {secrets: [notes]}\n", ""))
    assert "trifecta" in codes(result)


CASES = """\
version: 1
flow: notes
{tools}
cases:
  - name: reads
    inputs: {{name: a}}
    expect: {{outputs: {{text: milk}}}}
"""


def test_recorded_tests_start_no_server(notes, monkeypatch, capsys):
    monkeypatch.chdir(notes.root)
    notes.trust()
    lint(notes)
    tests = notes.root / "workflows" / "notes.test.yaml"
    tests.write_text(CASES.format(tools=""), encoding="utf-8")
    assert commands.test([]) == 1
    assert "has no answer for 'read_note'" in capsys.readouterr().out
    tests.write_text(
        CASES.format(tools="tools: {read_note: {text: milk, data: null}}"), encoding="utf-8"
    )
    assert commands.test([]) == 0
    tests.write_text(CASES.format(tools="tools: {raed_note: 1}"), encoding="utf-8")
    assert commands.test([]) == 1
    assert "'raed_note', which is not registered" in capsys.readouterr().out
    assert notes.log() == []


def test_doctor_names_the_state(notes, monkeypatch, capsys):
    monkeypatch.chdir(notes.root)
    lint(notes)
    doctor(None)
    assert "is not trusted on this computer: nothing that uses it" in capsys.readouterr().out
    notes.trust()
    assert doctor(None) == 0
    assert "MCP server 'notes' (Python, a program on this computer) is trusted" in (
        capsys.readouterr().out.replace("\n", " ")
    )
    notes.script.unlink()
    assert doctor(None) == 1
    assert notes.log() == []


def test_an_exported_file_cannot_use_a_server(notes):
    from texoflow.export.file import export_workflow

    notes.write(extra=PROVIDER)
    lint(notes)
    path = notes.root / "workflows" / "notes.flow.yaml"
    with pytest.raises(TexoError, match="which an exported file cannot use"):
        export_workflow(load(path, project=notes.project(), checkpoints=False), "openai")


def test_the_studio_shows_where_a_tool_is_from(notes):
    seen = Workspace(notes.root).overview()
    [tool] = seen["tools"]
    assert (tool["server"], tool["untrusted"]) == ("notes", True)
    assert tool["description"] == "Read one of the notes."
    [server] = seen["servers"]
    assert (server["state"], server["command"]) == ("not trusted", "texo mcp trust notes")
    (notes.root / LOCK_NAME).write_text("{}", encoding="utf-8")
    assert Workspace(notes.root).overview()["tools"][0]["description"] == ""
    assert notes.log() == []


def test_the_studio_warns_about_a_server_that_a_workflow_needs(notes):
    def warnings():
        saved = Workspace(notes.root).flow("notes")
        unsaved = Workspace(notes.root).check_flow(saved["spec"])
        found, again = (
            [(d["node"], d["severity"], d["message"] + d["fix"]) for d in seen["diagnostics"]]
            for seen in (saved, unsaved)
        )
        assert found == again
        return found

    lint(notes)
    [(node, severity, text)] = warnings()
    assert (node, severity) == ("read", "warning")
    assert "not trusted on this computer" in text
    assert text.endswith("texo mcp trust notes")
    lint(notes)  # says nothing: the files are fine
    notes.trust()
    assert warnings() == []
    script = notes.script.read_bytes()
    notes.script.unlink()
    [(node, severity, text)] = warnings()
    assert (node, severity) == ("read", "warning")
    assert "trust" not in text
    notes.script.write_bytes(script)
    (notes.root / LOCK_NAME).unlink()
    [(_, severity, text)] = warnings()  # the check of the files says it already
    assert severity == "error"
    assert notes.log() == []
