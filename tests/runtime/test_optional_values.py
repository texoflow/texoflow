"""Fields that may be left out: defaults at any depth, null, and what a tool then receives."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import Agent, RunError
from texoflow.project import Project
from texoflow.providers import FakeProvider
from texoflow.runtime.schema import problems, with_defaults
from texoflow.spec.fields import FieldSpec, object_of

NESTED = object_of(
    {
        "o": object_of({"c": FieldSpec(type="integer", default=5)}),
        "xs": FieldSpec(items=object_of({"d": FieldSpec(type="string", default="x")})),
        "note": FieldSpec(type="string", required=False),
    }
)


def test_defaults_are_filled_in_at_any_depth() -> None:
    value = {"o": {}, "xs": [{}, {"d": "y"}]}
    assert problems(value, NESTED) == []
    assert with_defaults(value, NESTED) == {
        "o": {"c": 5},
        "xs": [{"d": "x"}, {"d": "y"}],
        "note": None,
    }


def test_null_means_left_out_only_where_a_field_may_be_left_out() -> None:
    assert problems({"o": {}, "xs": [], "note": None}, NESTED) == []
    assert problems({"o": None, "xs": []}, NESTED) == ["o should be object, got null"]


def test_a_default_is_not_shared_between_results() -> None:
    spec = object_of({"xs": FieldSpec(type="array", default=[])})
    with_defaults({}, spec)["xs"].append("leak")
    assert with_defaults({}, spec) == {"xs": []}


@pytest.mark.parametrize(("value", "fits"), [(3, True), (3.0, True), (3.5, False), (True, False)])
def test_whole_numbers(value: Any, fits: bool) -> None:
    spec = FieldSpec(type="integer")
    assert (not problems(value, spec)) is fits
    if fits:
        assert type(with_defaults(value, spec)) is int


@pytest.mark.parametrize("given", [{}, {"note": None}])
def test_an_optional_input_reads_as_null(make_flow: FlowFactory, given: dict[str, Any]) -> None:
    flow = make_flow(
        """
        inputs:
          note: {type: string, required: false}
          o: {type: object, properties: {c: {type: integer, default: 5}}}
        nodes: {t: {type: transform, set: {note: $inputs.note, c: $inputs.o.c}}}
        """
    )
    result = flow.run(o={}, **given)
    assert result.nodes["t"].output == {"note": None, "c": 5}


def test_a_required_input_may_not_be_null(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "inputs: {n: {type: integer}}\nnodes: {t: {type: transform, set: {n: $inputs.n}}}\n"
    )
    with pytest.raises(RunError, match="got null"):
        flow.run(n=None)


def test_a_tool_keeps_its_own_default_for_null(make_flow: FlowFactory, project_copy: Path) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8")
        + '\n[tools.find]\nfunction = "fixture_tools:find"\n'
        + 'input_schema = {q = {type = "string"}, top = {type = "integer", required = false}}\n',
        encoding="utf-8",
    )
    seen: list[Any] = []

    def find(q: str, top: int = 10) -> None:
        seen.append((q, top))

    flow = make_flow(
        """
        inputs: {top: {type: integer, required: false}}
        nodes: {f: {type: tool, tool: find, input: {q: a, top: $inputs.top}}}
        """,
        tools={"find": find},
    )
    assert flow.run().ok
    assert flow.run(top=3).ok
    assert seen == [("a", 10), ("a", 3)]


def test_inputs_with_odd_keys_or_tuples(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs: {o: {type: object, properties: {a: {type: string}}}, xs: {type: array}}
        nodes: {t: {type: transform, set: {xs: $inputs.xs}}}
        """
    )
    with pytest.raises(RunError, match="unexpected field"):
        flow.run(o={"a": "x", 1: 2, "b": 3}, xs=[])
    assert flow.run(o={"a": "x"}, xs=(1, 2)).nodes["t"].output == {"xs": [1, 2]}
    with pytest.raises(RunError, match="may not start with"):
        flow.run(inputs={1: 2, "_a": 3})  # type: ignore[dict-item]  # what the test is about


def test_an_input_called_approve(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "inputs: {approve: {type: string}}\n"
        "nodes: {t: {type: transform, set: {a: $inputs.approve}}}\n"
    )
    with pytest.raises(RunError, match=r"inputs=\{'approve'"):
        flow.run(approve="yes")  # type: ignore[arg-type]  # the mistake the error is for
    assert flow.run(inputs={"approve": "yes"}).ok


def test_an_agent_alone_checks_its_input(project_copy: Path) -> None:
    project = Project.load(project_copy)
    provider = FakeProvider(["ok"])
    agent = Agent(
        "A", "d", "t", "fast", project=project, provider=provider,
        input_schema={"q": {"type": "string"}, "n": {"type": "integer", "default": 2}},
    )  # fmt: skip
    with pytest.raises(RunError, match="does not match its input_schema"):
        agent.run(q=5)
    agent.run(q="x")
    assert '"n": 2' in provider.calls[0].messages[1].content


def test_merge_keeps_edge_order_and_leaves_out_other_branches(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          zeta: {type: transform, set: {v: z}}
          alpha: {type: transform, set: {v: a}}
          choose:
            type: branch
            cases: [{when: "1 == 1", goto: alpha}]
            default: m
          m: {type: merge, mode: list}
        edges: [[choose, alpha], [zeta, m], [alpha, m], [choose, m]]
        """
    )
    assert flow.run().nodes["m"].output == [{"v": "z"}, {"v": "a"}]


def test_a_field_named_like_a_python_word(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs: {o: {type: object, properties: {class: {type: string}}}}
        nodes:
          b: {type: branch, cases: [{when: '$inputs.o.class == "bug"', goto: x}], default: y}
          x: {type: transform, set: {}}
          y: {type: transform, set: {}}
        edges: [[b, x], [b, y]]
        """
    )
    assert flow.run(o={"class": "bug"}).nodes["y"].status == "skipped"


def test_a_loop_step_may_not_be_called_rounds(make_flow: FlowFactory) -> None:
    with pytest.raises(Exception, match="named 'rounds'"):
        make_flow(
            "nodes: {l: {type: loop, max_rounds: 1, nodes: {rounds: {type: transform, set: {}}}}}\n"
        )
