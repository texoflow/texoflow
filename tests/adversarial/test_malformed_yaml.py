"""Whatever is in a flow file, the answer is a SpecError with a fix, soon, and never a crash."""

from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from texoflow.errors import Diagnostic, SpecError
from texoflow.spec import AgentSpec, FlowSpec, load_flow, parse_yaml, validate


def parse_flow(text: str) -> FlowSpec:
    return validate(FlowSpec, parse_yaml(text))


def problems_in(text: str) -> list[Diagnostic]:
    try:
        parse_flow(text)
    except SpecError as error:
        return error.diagnostics
    return []


def parse_agent(text: str) -> AgentSpec:
    return validate(AgentSpec, parse_yaml(text))


HEAD = "version: 1\nname: t\n"
FIXTURES = Path(__file__).parents[1] / "fixtures" / "project"

BROKEN = {
    "empty": "",
    "only a comment": "# nothing here\n",
    "only a mark": "---\n",
    "a list": "- a\n- b\n",
    "a number": "7\n",
    "two documents": HEAD + "nodes: {a: {type: merge}}\n---\nversion: 1\n",
    "tab indent": HEAD + "nodes:\n\ta: {type: merge}\n",
    "open bracket": HEAD + "nodes: {a: {type: merge}\n",
    "open quote": HEAD + 'nodes: {a: {type: "merge}}\n',
    "a key twice": HEAD + "nodes:\n  a: {type: merge}\n  a: {type: merge}\n",
    "a merge key": HEAD + "nodes:\n  a:\n    <<: {type: merge}\n",
    "an unknown alias": HEAD + "nodes: *all\n",
    "a list as a key": HEAD + "nodes:\n  ? [a, b]\n  : {type: merge}\n",
    "a mapping as a key": HEAD + "nodes:\n  ? {a: b}\n  : {type: merge}\n",
    "a number as a step": HEAD + "nodes:\n  1: {type: merge}\n",
    "nothing as a step": HEAD + "nodes:\n  a:\n",
    "a list of steps": HEAD + "nodes:\n  - {type: merge}\n",
    "nothing as a key": HEAD + "nodes:\n  ~: {type: merge}\n",
    "a type that is a list": HEAD + "nodes: {a: {type: [merge]}}\n",
    "a type that is a mapping": HEAD + "nodes: {a: {type: {merge: 1}}}\n",
    "edges of one": HEAD + "nodes: {a: {type: merge}}\nedges: [[a]]\n",
    "edges as text": HEAD + "nodes: {a: {type: merge}}\nedges: a -> b\n",
    "a version in words": "version: one\nname: t\nnodes: {a: {type: merge}}\n",
    "a version of yes": "version: true\nname: t\nnodes: {a: {type: merge}}\n",
    "a yaml directive": "%YAML 9.9\n---\n" + HEAD + "nodes: {}\n",
    "a python object": HEAD + "nodes: !!python/object/apply:os.system ['echo hi']\n",
    "a binary value": HEAD + "nodes: !!binary aGVsbG8=\n",
    "a set": HEAD + "nodes: !!set {a, b}\n",
    "a null character": HEAD + "nodes: {a: {type: merge\0}}\n",
    "a bell": HEAD + "nodes: {a: {type: merge\a}}\n",
}


@pytest.mark.parametrize("text", BROKEN.values(), ids=BROKEN.keys())
def test_broken_files_are_explained(text: str) -> None:
    for parse in (parse_flow, parse_agent):
        with pytest.raises(SpecError) as caught:
            parse(text)
        for diagnostic in caught.value.diagnostics:
            assert diagnostic.message.strip()
            assert diagnostic.fix.strip(), diagnostic.render()


@pytest.mark.parametrize("raw", [b"\xff\xfev\x00e\x00", b"\x00" * 50, b"\x80\x81", b"PK\x03\x04"])
def test_files_that_are_not_text(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "t.flow.yaml"
    path.write_bytes(raw)
    with pytest.raises(SpecError) as caught:
        load_flow(path)
    assert all(d.fix for d in caught.value.diagnostics)


@pytest.mark.parametrize("line_end", ["\r\n", "\r", "\n\n"])
def test_other_line_ends_mean_the_same(line_end: str) -> None:
    text = (FIXTURES / "workflows" / "review_loop.flow.yaml").read_text(encoding="utf-8")
    changed = parse_flow(text.replace("\n", line_end))
    assert changed == parse_flow(text)


def test_real_files_with_random_damage() -> None:
    """Cut, doubled and swapped pieces of real files: valid, or a SpecError with a fix."""
    rng = random.Random(20261223)  # noqa: S311 - test data: the same damage on every run
    texts = [p.read_text(encoding="utf-8") for p in (FIXTURES / "workflows").glob("*.yaml")]
    marks = [*":{}[],&*!|>'\"%@`#-? \t\n\0\\", "\ud7ff", "\u2028", "\ufeff", "---\n", "<<: "]
    refused, started = 0, time.perf_counter()
    for _ in range(150):
        text = rng.choice(texts)
        for _ in range(rng.randint(1, 4)):
            at = rng.randrange(len(text))
            to = min(len(text), at + rng.randint(1, 40))
            text = rng.choice(
                [
                    text[:at] + text[to:],
                    text[:to] + text[at:],
                    text[:at] + rng.choice(marks) + text[at:],
                ]
            )
        problems = problems_in(text)
        refused += bool(problems)
        assert all(d.fix.strip() for d in problems), [d.render() for d in problems]
    assert refused > 50
    assert time.perf_counter() - started < 60
