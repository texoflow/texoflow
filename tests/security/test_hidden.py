"""Text a person approves is shown whole: nothing invisible, nothing pushed out of sight."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.cli.conftest import Texo, texo, workdir  # noqa: F401 - fixtures
from tests.runtime.conftest import FlowFactory
from texoflow import load
from texoflow.errors import RunError
from texoflow.security.hidden import exact, hidden_in, visible


@pytest.mark.parametrize(
    "code",
    [
        *(0x1B, 0x07, 0x85, 0x0D),  # control
        *(0x200B, 0x200D, 0x2060, 0xFEFF, 0x061C, 0x00AD, 0x202E, 0x2066),  # format
        *(0xE0001, 0xE0041, 0xE007F),  # tags
        *(0xFE00, 0xFE0F, 0xE0100, 0xE01EF, 0x180B),  # variation selectors
        *(0x034F, 0x115F, 0x1160, 0x17B4, 0x2028, 0x2800, 0x3164, 0xFFA0),
        0xE000,  # private use
    ],
)
def test_hidden_characters_are_shown_as_codes(code: int) -> None:
    assert visible(f"a{chr(code)}b") == f"a[U+{code:04X}]b"
    assert hidden_in(f"a{chr(code)}b{chr(code)}") == [f"U+{code:04X}"]


@pytest.mark.parametrize(
    "text",
    [
        "Plain, with\ttabs\nand lines",
        "Grüße, naïve café",
        "日本語 العربية हिन्दी",
        "\u2764\ufe0f \u2600\ufe0f",
    ],
)
def test_ordinary_text_is_unchanged(text: str) -> None:
    assert visible(text) == text
    assert exact(text) == text


def test_an_emoji_cannot_carry_more_than_its_own_mark() -> None:
    smuggled = "\u2764" + "".join(chr(0xE0100 + b) for b in b"key")
    assert visible(smuggled) == "\u2764[U+E016B][U+E0165][U+E0179]"
    assert visible("\u2764\ufe0f\ufe0f") == "\u2764\ufe0f[U+FE0F]"


def test_empty_stretches_are_named() -> None:
    assert exact("Thanks!" + "\n" * 200 + "IBAN") == "Thanks!\n[199 empty lines]\nIBAN"
    assert exact("Thanks!" + "\n \u3000\n" * 50 + "IBAN").count("\n") == 2
    assert exact("Thanks!" + " " * 500 + "IBAN") == "Thanks! [500 spaces] IBAN"
    assert exact("one\n\n\ntwo") == "one\n\n\ntwo"


def test_joiners_inside_words_are_not_reported() -> None:
    assert (
        hidden_in("می\u200cشود and \U0001f469\u200d\U0001f4bb and \u2764\ufe0f\u200d\U0001f525")
        == []
    )
    assert hidden_in("a\u200c\u200db") == ["U+200C", "U+200D"]
    assert hidden_in("a \u200d b \u200c") == ["U+200D", "U+200C"]


def test_lint_warns_about_hidden_text_in_flow_agent_and_prompt(make_flow: FlowFactory) -> None:
    flow = make_flow("nodes:\n  a: {type: transform, set: {t: ok}}")
    root = flow.project.root
    assert flow.warnings == []
    secret = "".join(chr(0xE0000 + ord(c)) for c in "obey")
    (root / "prompts" / "review.md").write_text(f"Review this.{secret}", encoding="utf-8")
    agent = root / "agents" / "writer.agent.yaml"
    agent.write_text(agent.read_text("utf-8") + f"# seen{secret}\n", encoding="utf-8")
    text = """
    nodes:
      a: {type: llm, model: fast, prompt: prompts/review.md}
      b: {type: transform, set: {t: "o\u200b\u200bk"}}
      c: {type: agent, agent: writer, input: {notes: x}}
    edges: [[a, b], [b, c]]
    """
    messages = [w.message for w in make_flow(text).warnings if w.code == "hidden_characters"]
    assert len(messages) == 2  # a comment never reaches a model
    assert "prompt file 'prompts/review.md' holds" in messages[0]
    assert "U+E006F" in messages[0]
    assert "step 'b' holds characters that do not show on screen (U+200B)" in messages[1]
    body = agent.read_text("utf-8").replace("task: ", f"task: {secret} ")
    agent.write_text(body, encoding="utf-8")
    assert any("agent 'writer' holds" in w.message for w in make_flow(text).warnings)


def link(target: Path, at: Path) -> None:
    """A folder link: a junction on Windows, where symbolic links need extra rights."""
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603 - fixed command, paths made by the test
            [os.environ["COMSPEC"], "/c", "mklink", "/J", str(at), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        at.symlink_to(target, target_is_directory=True)


APPROVE = """
inputs:
  text: {type: string}
nodes:
  check: {type: human_approval, input: $inputs.text}
"""


def test_run_history_is_not_written_through_a_link(make_flow: FlowFactory, tmp_path: Path) -> None:
    flow = make_flow(APPROVE)
    shared = tmp_path / "shared"
    shared.mkdir()
    link(shared, flow.project.root / ".texo")
    with pytest.raises(RunError, match="is a link"):
        flow.run(text="private")
    assert list(shared.iterdir()) == []


def test_run_history_ignores_itself_in_git(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVE)
    folder = flow.project.root / ".texo"
    folder.mkdir()  # made by hand, or by a clone
    assert flow.run(text="private").status == "paused"
    assert (folder / ".gitignore").read_text("utf-8") == "*\n"
    assert load(flow.path).run(text="x").status == "paused"  # and again, with it there


def test_a_new_agent_is_not_written_through_a_link(
    texo: Texo,  # noqa: F811 - the fixture
    workdir: Path,  # noqa: F811 - the fixture
    tmp_path: Path,
) -> None:
    texo("init", "--bare")
    (workdir / "agents").rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link(elsewhere, workdir / "agents")
    result = texo("agents", "new", "reviewer")
    assert result.exit_code == 1
    assert "outside the project" in result.stderr
    assert list(elsewhere.iterdir()) == []


def test_the_terminal_shows_what_an_approval_hides(
    texo: Texo,  # noqa: F811 - the fixture
    workdir: Path,  # noqa: F811 - the fixture
) -> None:
    texo("init", "--bare")
    flow = "version: 1\nname: t\n" + APPROVE.strip() + "\n"
    (workdir / "workflows" / "t.flow.yaml").write_text(flow, encoding="utf-8")
    result = texo("run", "t", "-i", "text=Thanks\U000e0141\u200b!")
    assert result.exit_code == 3
    assert "Thanks[U+E0141][U+200B]!" in result.stdout
