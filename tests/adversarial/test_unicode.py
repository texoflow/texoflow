"""Text in any script survives a run unchanged; text that is not real text is refused."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import FlowFactory
from texoflow.cli.scaffold import init_project
from texoflow.errors import RunError, SpecError
from texoflow.providers import FakeProvider, tool_call
from texoflow.spec import FlowSpec, dump_model, parse_yaml, validate


def parse_flow(text: str) -> FlowSpec:
    return validate(FlowSpec, parse_yaml(text))


TEXTS = {
    "chinese": "漢字とかな",
    "right to left": "שלום עולם",
    "joined emoji": "👩‍👩‍👧‍👦 🏳️‍🌈 🇮🇳",
    "beyond the basic plane": "𠮷野家 𓀀",
    "two ways to write é": "\u00e9 e\u0301",
    "line separators": "a\u2028b\u2029c\u0085d",
    "null and controls": "a\x00b\x1b[31mc\x7f",
    "hidden": "a\u200bb\u202ec\U000e0041",
    "not a character": "a\uffffb\ufdd0",
    "byte order mark": "\ufeffstart",
    "windows line ends": "a\r\nb\rc\n",
    "case that changes length": "ŉ ß İ ﬃ",
}

START = "from texoflow.cli import main; main()"
ECHO = """
inputs:
  text: {type: string}
outputs:
  out: {type: string, from: $fill.text}
  reply: {type: string, from: $ask.text}
nodes:
  copy: {type: transform, set: {text: $inputs.text}}
  fill: {type: transform, template: "{{ text }}", input: {text: $copy.text}}
  ask: {type: llm, model: fast, prompt: "Say {{ text }}", input: {text: $copy.text}}
edges:
  - [copy, fill]
  - [copy, ask]
"""


@pytest.mark.parametrize("text", TEXTS.values(), ids=TEXTS.keys())
def test_text_comes_out_as_it_went_in(make_flow: FlowFactory, text: str) -> None:
    provider = FakeProvider([text])
    flow = make_flow(ECHO, provider=provider)
    result = flow.run(text=text).raise_for_status()
    assert result.outputs == {"out": text, "reply": text}
    assert f"Say {text}" in provider.calls[0].messages[-1].content
    saved = flow.runtime.store.nodes(result.run_id)  # read back from the history file
    assert saved["copy"].output == {"text": text}


@pytest.mark.parametrize("code", [0xD800, 0xDFFF, 0xDC80])
def test_half_a_character_is_refused(make_flow: FlowFactory, code: int) -> None:
    flow = make_flow(ECHO, provider=FakeProvider(["ok"]))
    with pytest.raises(RunError) as caught:
        flow.run(text=f"a{chr(code)}b")
    assert caught.value.fix


def test_half_a_character_from_a_model_is_replaced(make_flow: FlowFactory) -> None:
    result = make_flow(ECHO, provider=FakeProvider(["a\ud800b"])).run(text="hi")
    assert result.raise_for_status().outputs["reply"] == "a\ufffdb"


def test_half_a_character_in_a_tool_call_is_replaced(make_flow: FlowFactory) -> None:
    provider = FakeProvider([tool_call("web_search", query="\ud800"), "Done."])
    flow = make_flow(
        """
        nodes:
          find:
            type: agent
            agent: {name: F, description: Finds., task: Find it., model: fast, tools: [web_search]}
        """,
        provider=provider,
        tools={"web_search": lambda query: {"results": [query]}},
    )
    result = flow.run().raise_for_status()
    (call,) = result.nodes["find"].meta["tool_calls"]
    assert (call["arguments"], call["ok"]) == ({"query": "\ufffd"}, True)


@pytest.mark.parametrize("text", TEXTS.values(), ids=TEXTS.keys())
def test_text_in_a_flow_file_survives_saving(text: str) -> None:
    source = (
        "version: 1\nname: t\nnodes:\n"
        f"  a: {{type: transform, set: {{text: {json.dumps(text)}}}}}\n"  # JSON quoting is YAML too
    )
    flow = parse_flow(source)
    again = parse_flow(dump_model(flow))
    assert again == flow
    assert again.model_dump()["nodes"]["a"]["set"] == {"text": text}


@pytest.mark.parametrize("name", ["café", "名前", "a\u200bb", "ａ", "a\u0301"])  # noqa: RUF001
def test_ids_are_plain_letters(name: str) -> None:
    """Two ids that look the same are never different ids."""
    with pytest.raises(SpecError):
        parse_flow(f"version: 1\nname: t\nnodes:\n  {name}: {{type: merge}}\n")


@pytest.mark.parametrize("encoding", ["cp1252", "ascii", "utf-8"])
def test_the_terminal_shows_what_its_encoding_can(tmp_path: Path, encoding: str) -> None:
    """Piped on Windows, Python writes an old code page: a run must not fail over that."""
    root = tmp_path / "שלום 漢字"
    init_project(root, "hello")
    (root / "workflows" / "echo.flow.yaml").write_text(
        "version: 1\nname: echo\ninputs: {t: {type: string}}\n"
        "outputs: {o: {type: string, from: $a.t}}\n"
        "nodes: {a: {type: transform, set: {t: $inputs.t}}}\n",
        encoding="utf-8",
    )
    done = subprocess.run(  # noqa: S603 - our own command with fixed arguments
        [sys.executable, "-c", START, "run", "echo", "-i", "t=漢 é"],
        cwd=root,
        env={**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"},
        capture_output=True,
        timeout=60,
        check=False,
    )
    shown = done.stdout.decode(encoding)
    assert done.returncode == 0, done.stderr.decode(encoding)
    assert ("漢 é" if encoding == "utf-8" else "\\u6f22 ") in shown
