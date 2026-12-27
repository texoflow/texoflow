"""The public API surface, run inputs, and the small runtime helpers."""

from __future__ import annotations

import subprocess  # nosec B404 - runs this test's own Python with fixed arguments
import sys
from pathlib import Path
from typing import Any

import pytest

import texoflow
from tests.conftest import FIXTURE_PROJECT
from tests.runtime.conftest import FlowFactory
from texoflow.errors import BudgetError, CompileError, RunError
from texoflow.providers import FakeProvider
from texoflow.runtime.budget import Budget, tightest
from texoflow.runtime.checkpoints import MemoryStore, NodeRecord, RunRecord, SqliteStore
from texoflow.runtime.context import prompt_with_input, render
from texoflow.runtime.schema import json_schema, parse_json_reply, problems
from texoflow.runtime.values import MAX_VALUE_BYTES, Scope, ensure_json, lookup, resolve
from texoflow.spec.common import Ref
from texoflow.spec.fields import FieldSpec, object_of


def test_public_names() -> None:
    assert set(texoflow.__all__) == {
        "Agent",
        "AgentResult",
        "CompileError",
        "NodeResult",
        "RunError",
        "RunResult",
        "SpecError",
        "TexoError",
        "Workflow",
        "__version__",
        "load",
    }
    for name in texoflow.__all__:
        assert getattr(texoflow, name) is not None
    with pytest.raises(AttributeError):
        texoflow.not_a_thing  # noqa: B018  # type: ignore[attr-defined]  # testing the error
    assert "load" in dir(texoflow)


def test_import_texoflow_stays_light() -> None:
    code = (
        "import sys, texoflow; "
        "heavy = [m for m in ('httpx', 'jinja2', 'pydantic', 'ruamel', 'sqlite3', 'keyring') "
        "if m in sys.modules]; print(','.join(heavy))"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == ""


def test_fixture_support_triage_end_to_end() -> None:
    fake = FakeProvider(
        [{"category": "billing", "urgent": False}, {"agent": "billing_agent"}, {"reply": "Done."}]
    )
    flow = texoflow.load(
        FIXTURE_PROJECT / "workflows" / "support_triage.flow.yaml", provider=fake, checkpoints=False
    )
    assert repr(flow) == "Workflow(name='support_triage', nodes=3)"
    paused = flow.run(ticket="I was charged twice")
    done = flow.resume(paused.run_id, approved=True)
    assert done.outputs == {"reply": "Done."}
    assert done.ok


def test_load_refuses_a_flow_with_errors(project_copy: Path) -> None:
    path = project_copy / "workflows" / "bad.flow.yaml"
    path.write_text(
        "version: 1\nname: bad\nnodes:\n  a: {type: agent, agent: nobody}\n", encoding="utf-8"
    )
    with pytest.raises(CompileError, match="no agent 'nobody'"):
        texoflow.load(path, provider=FakeProvider())


def test_load_with_an_explicit_project_path(project_copy: Path) -> None:
    flow = texoflow.load(
        project_copy / "workflows" / "digest.flow.yaml",
        project=project_copy,
        provider=FakeProvider(),
    )
    assert flow.project.root == project_copy.resolve()


INPUTS = """
inputs:
  text: {type: string}
  count: {type: integer, required: false, default: 2}
  tags: {type: array, items: {type: string}, required: false}
outputs:
  echo: {type: object, from: $inputs}
nodes:
  a: {type: transform, set: 1}
"""


def test_inputs_as_keywords_or_mapping_with_defaults(make_flow: FlowFactory) -> None:
    flow = make_flow(INPUTS)
    # "tags" is optional: a step can read it, as null, when nobody passed it.
    assert flow.run(text="hi").outputs == {"echo": {"text": "hi", "count": 2, "tags": None}}
    assert flow.run(inputs={"text": "hi", "count": 5}).outputs["echo"]["count"] == 5


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "Missing input 'text'"),
        ({"text": 3}, "text should be string"),
        ({"text": "a", "tags": ["x", 2]}, r"tags\[1\] should be string"),
        ({"text": "a", "colour": "red"}, "Unknown input"),
        ({"text": "a", "_private": 1}, "may not start with '_'"),
    ],
)
def test_bad_inputs_fail_before_running(
    make_flow: FlowFactory, kwargs: dict[str, Any], message: str
) -> None:
    flow = make_flow(INPUTS)
    with pytest.raises(RunError, match=message):
        flow.run(**kwargs)
    assert flow.history() == []


def test_inputs_in_both_forms_are_refused(make_flow: FlowFactory) -> None:
    with pytest.raises(RunError, match="not both"):
        make_flow(INPUTS).run({"text": "a"}, text="b")


def test_failed_result_raise_for_status(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "nodes:\n  a: {type: llm, model: fast, prompt: x}\n", provider=FakeProvider([])
    )
    result = flow.run()
    assert not result.ok
    with pytest.raises(RunError, match="no scripted response left"):
        result.raise_for_status()


def test_missing_provider_key_is_explained(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "nodes:\n  a: {type: llm, model: fast, prompt: x}\n", provider=None, secrets={}
    )
    result = flow.run()
    assert result.status == "failed"
    assert "Secret 'openai' is not stored" in (result.error or "")
    assert "texo secrets set openai" in (result.error or "")


# --------------------------------------------------------------- helpers


def test_resolve_references_and_escapes() -> None:
    scope = Scope(inputs={"q": "tea"}, results={"a": {"x": [10, 20]}, "skipped": None})
    value = {"q": "$inputs.q", "second": "$a.x.1", "lit": "$$5", "gone": "$skipped.any", "n": 3}
    assert resolve(value, scope) == {"q": "tea", "second": 20, "lit": "$5", "gone": None, "n": 3}
    with pytest.raises(RunError, match="past the end"):
        lookup(Ref("a", ("x", "9")), scope)
    with pytest.raises(RunError, match="has no result yet"):
        lookup(Ref("later"), scope)
    with pytest.raises(RunError, match="only available inside a map"):
        lookup(Ref("item"), scope)
    with pytest.raises(RunError, match="only available inside a loop"):
        lookup(Ref("loop"), scope)


def test_nested_scopes_see_outer_results() -> None:
    outer = Scope(inputs={}, results={"a": 1})
    inner = outer.child(item="x")
    inner.results["b"] = 2
    assert resolve(["$a", "$b", "$item"], inner) == [1, 2, "x"]


def test_ensure_json_copies_and_limits() -> None:
    assert ensure_json((1, 2), "v") == [1, 2]
    with pytest.raises(RunError, match="not plain JSON"):
        ensure_json(float("nan"), "v")
    with pytest.raises(RunError, match="larger than"):
        ensure_json("x" * (MAX_VALUE_BYTES + 1), "v")


def test_json_schema_and_problems() -> None:
    spec = object_of(
        {
            "a": FieldSpec(enum=["x", "y"]),
            "b": FieldSpec(type="array", items=FieldSpec(type="integer")),
            "c": FieldSpec(type="string", required=False),
        }
    )
    assert json_schema(spec) == {
        "type": "object",
        "properties": {
            "a": {"type": "string", "enum": ["x", "y"]},
            "b": {"type": "array", "items": {"type": "integer"}},
            "c": {"type": "string"},
        },
        "required": ["a", "b"],
        "additionalProperties": False,
    }
    assert problems({"a": "x", "b": [1]}, spec) == []
    assert problems({"a": "z", "b": [1, "2"], "d": 1}, spec) == [
        'a should be one of "x", "y", got "z"',
        "b[1] should be integer, got a string",
        "unexpected field(s): d",
    ]
    assert problems([], spec) == ["the reply should be object, got a list"]
    assert problems({"b": True}, spec)[:2] == ["a is missing", "b should be array, got a boolean"]


def test_parse_json_reply() -> None:
    assert parse_json_reply(' {"a": 1} ') == {"a": 1}
    assert parse_json_reply('```\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_json_reply("nope")
    # Python 3.14 reads this deep on some systems; then our own limit refuses it.
    with pytest.raises(ValueError, match=r"nested (too deeply|more than 100)"):
        parse_json_reply("[" * 100_000 + "]" * 100_000)


def test_prompt_with_input() -> None:
    assert prompt_with_input("Hi {{ name }}", {"name": "Ada"}, "p") == "Hi Ada"
    assert prompt_with_input("Summarise.", None, "p") == "Summarise."
    assert prompt_with_input("Summarise.", "text", "p") == "Summarise.\n\nInput:\ntext"
    assert render("{{ input | json }}", {"input": {"a": 1}}, "p") == '{"a": 1}'
    with pytest.raises(RunError, match="could not be filled in"):
        render("{{ missing }}", {}, "Prompt")


def test_budget_parents_and_tightest() -> None:
    run = Budget(max_cost_usd=1.0)
    agent = run.child(0.5, "agent 'A'", "fix")
    agent.add(0.6)
    assert run.spent == pytest.approx(0.6)
    with pytest.raises(BudgetError, match="agent 'A'"):
        agent.reserve(0)
    run.reserve(0)
    assert tightest(None, 2.0, 1.5) == 1.5
    assert tightest(None) is None


@pytest.mark.parametrize("make_store", [MemoryStore, "sqlite"])
def test_stores_behave_the_same(make_store: Any, tmp_path: Path) -> None:
    store = (
        SqliteStore(tmp_path / ".texo" / "runs.sqlite") if make_store == "sqlite" else make_store()
    )
    run_id = "a" * 32
    store.start(RunRecord(run_id=run_id, flow="f", fingerprint="x", status="running", inputs={}))
    store.save_node(run_id, NodeRecord(node_id="n", status="completed", output={"v": [1]}))
    store.update(
        RunRecord(
            run_id=run_id,
            flow="f",
            fingerprint="x",
            status="paused",
            inputs={},
            pending=[{"node": "n", "message": "ok?"}],
        )
    )
    record = store.get(run_id)
    assert record is not None
    assert (record.status, record.pending) == ("paused", [{"node": "n", "message": "ok?"}])
    assert store.nodes(run_id)["n"].output == {"v": [1]}
    assert store.claim(run_id, "paused") is True
    assert store.claim(run_id, "paused") is False
    assert [r.run_id for r in store.recent()] == [run_id]
    assert store.get("b" * 32) is None


def test_keychain_reads_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    import keyring
    from keyring.errors import KeyringError

    from texoflow.security.secrets import SERVICE, keychain, source_from

    asked: list[tuple[str, str]] = []

    def fake_get(service: str, name: str) -> str:
        asked.append((service, name))
        return "value"

    monkeypatch.setattr(keyring, "get_password", fake_get)
    assert keychain("openai") == "value"
    assert asked == [(SERVICE, "openai")]
    monkeypatch.delenv("TEXO_ALLOW_ENV_SECRETS", raising=False)
    assert source_from(None)("openai") == "value"  # the default source reads the keychain
    assert asked[-1] == (SERVICE, "openai")

    def broken(service: str, name: str) -> str:
        raise KeyringError("locked")

    monkeypatch.setattr(keyring, "get_password", broken)
    with pytest.raises(RunError, match="keychain could not be used"):
        keychain("openai")
