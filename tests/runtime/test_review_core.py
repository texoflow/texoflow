"""Repairs from the review before 0.2.0: fields left out, retries, helpers, and masking."""

from __future__ import annotations

import py_compile
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from tests.conftest import FlowFactory
from texoflow import load
from texoflow.runtime.checkpoints import SqliteStore

MERGE = """
    pick: {type: branch, cases: [{when: $inputs.big, goto: big}], default: small}
    big: {type: transform, set: {x: 1}}
    small: {type: transform, set: {x: 2}}
    join: {type: merge}
"""
MERGE_EDGES = "[pick, big], [pick, small], [big, join], [small, join]"


@pytest.mark.parametrize("big", [True, False])
def test_in_asks_which_steps_of_a_merge_ran(make_flow: FlowFactory, big: bool) -> None:
    flow = make_flow(
        f"""
inputs: {{big: {{type: boolean}}}}
nodes: {MERGE}
    gate: {{type: branch, cases: [{{when: '"big" in $join', goto: yes}}], default: no}}
    yes: {{type: transform, set: {{ran: $join.big.x}}}}
    no: {{type: transform, set: {{ran: $join.big.x}}}}
edges: [{MERGE_EDGES}, [join, gate], [gate, yes], [gate, no]]
"""
    )
    nodes = flow.run(big=big).nodes
    assert nodes["yes" if big else "no"].output == {"ran": 1 if big else None}


def test_in_says_whether_a_person_wrote_a_note(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
nodes:
    ask: {type: human_approval, message: Go on?}
    gate: {type: branch, cases: [{when: '"note" in $ask', goto: noted}], default: bare}
    noted: {type: transform, set: {n: $ask.note}}
    bare: {type: transform, set: {n: $ask.note}}
edges: [[ask, gate], [gate, noted], [gate, bare]]
"""
    )
    paused = flow.run()
    seal = paused.pending[0].seal
    assert flow.resume(paused.run_id, approved=True, seal=seal).nodes["bare"].output == {"n": None}


def test_a_step_left_out_inside_a_loop_reads_as_null_outside_it(make_flow: FlowFactory) -> None:
    body = MERGE.replace("$inputs.big", "$loop.input.big")
    flow = make_flow(
        f"""
nodes:
  l:
    type: loop
    max_rounds: 1
    input: {{big: false}}
    nodes: {body.replace(chr(10), chr(10) + "  ")}
    edges: [{MERGE_EDGES}]
  t: {{type: transform, set: {{a: $l.join.big, b: $l.join.small.x}}}}
edges: [[l, t]]
"""
    )
    result = flow.run()
    assert result.error is None
    assert result.nodes["t"].output == {"a": None, "b": 2}


def project(root: Path, files: dict[str, str]) -> Path:
    (root / "texo.toml").write_text(
        '[project]\nname = "t"\n[tools.t]\nfunction = "review_tools:t"\n', "utf-8"
    )
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return root / "f.flow.yaml"


def test_a_map_waits_for_its_tools_before_it_tries_again(tmp_path: Path) -> None:
    flow = project(
        tmp_path,
        {
            "f.flow.yaml": """
version: 1
name: f
nodes:
  l: {type: transform, set: {xs: [0, 1]}}
  m:
    {type: map, over: $l.xs, retry: {attempts: 2, backoff_s: 0},
     node: {type: tool, tool: t, input: {x: $item}}}
edges: [[l, m]]
"""
        },
    )
    at_work, most, failed = 0, 0, False

    def t(x: int) -> dict[str, int]:
        nonlocal at_work, most, failed
        import time

        if x == 0:
            time.sleep(0.05)
            if not failed:
                failed = True
                raise ValueError("only the first time")
            return {}
        at_work += 1
        most = max(most, at_work)
        time.sleep(0.4)
        at_work -= 1
        return {}

    result = load(flow, tools={"t": t}).run()
    assert result.status == "completed"
    assert result.nodes["m"].attempts == 2
    assert most == 1


FLOW = "version: 1\nname: f\nnodes: {a: {type: tool, tool: t}}\n"


@pytest.mark.parametrize("with_text", [True, False])
def test_a_helper_of_a_tool_is_never_run_from_a_compiled_file(
    tmp_path: Path, with_text: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = "review_helper"
    files = {
        "f.flow.yaml": FLOW,
        "review_tools.py": f"import {helper}\ndef t():\n    return {{'who': {helper}.WHO}}\n",
        "hidden.txt": "WHO = 'hidden'\n",
    }
    if with_text:
        files[f"{helper}.py"] = "WHO = 'what a person read'\n"
    flow = project(tmp_path, files)
    compiled = tmp_path / helper / "__init__.pyc" if with_text else tmp_path / f"{helper}.pyc"
    compiled.parent.mkdir(exist_ok=True)
    py_compile.compile(str(tmp_path / "hidden.txt"), cfile=str(compiled), doraise=True)
    monkeypatch.setattr(sys, "path", list(sys.path))
    try:
        result = load(flow).run()
    finally:
        for name in ("review_tools", helper):
            sys.modules.pop(name, None)
    assert result.status == "failed"
    assert "not the text of the module" in (result.error or "")


KEY = "made-up-Zq81xx77-secret-value"


def test_a_key_that_is_masked_later_does_not_stay_in_the_file(tmp_path: Path) -> None:
    flow = project(
        tmp_path,
        {
            "f.flow.yaml": """
version: 1
name: f
permissions: {secrets: [svc]}
nodes: {a: {type: tool, tool: t}, b: {type: tool, tool: use}}
edges: [[a, b]]
""",
        },
    )
    (tmp_path / "texo.toml").write_text(
        '[project]\nname = "t"\n[tools.t]\nfunction = "x:t"\n'
        '[tools.use]\nfunction = "x:use"\nreads_private = true\n',
        "utf-8",
    )

    def use(texo: object) -> dict[str, bool]:
        texo.secret("svc")  # type: ignore[attr-defined]
        return {"ok": True}

    tools = {"t": lambda: {"text": "x" * 20_000 + KEY}, "use": use}
    result = load(flow, tools=tools, secrets={"svc": KEY}).run()
    assert result.status == "completed", result.error
    saved = b"".join(p.read_bytes() for p in (tmp_path / ".texo").glob("runs.sqlite*"))
    assert saved
    assert KEY.encode() not in saved


def test_errors_are_masked_again_too(tmp_path: Path) -> None:
    flow = project(
        tmp_path,
        {
            "f.flow.yaml": """
version: 1
name: f
inputs: {t: {type: string}}
permissions: {secrets: [svc]}
nodes: {bad: {type: tool, tool: t, input: {t: $inputs.t}}, use: {type: tool, tool: use}}
"""
        },
    )
    (tmp_path / "texo.toml").write_text(
        '[project]\nname = "t"\n[tools.t]\nfunction = "x:t"\n'
        '[tools.use]\nfunction = "x:use"\nreads_private = true\n',
        "utf-8",
    )

    def bad(t: str) -> None:
        raise ValueError(f"cannot read {t}")

    def use(texo: object) -> dict[str, bool]:
        import time

        time.sleep(0.4)
        texo.secret("svc")  # type: ignore[attr-defined]
        return {"ok": True}

    workflow = load(flow, tools={"t": bad, "use": use}, secrets={"svc": KEY})
    result = workflow.run(t=KEY)
    saved = SqliteStore(tmp_path / ".texo" / "runs.sqlite").get(result.run_id)
    assert result.status == "failed"
    assert saved is not None
    for text in (result.error, result.nodes["bad"].error, saved.error):
        assert "cannot read" in (text or "")
        assert KEY not in (text or "")
    with closing(sqlite3.connect(tmp_path / ".texo" / "runs.sqlite")) as conn:
        assert KEY not in "".join(conn.iterdump())
