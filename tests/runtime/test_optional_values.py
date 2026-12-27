"""Fields that may be left out: defaults at any depth, null, and what a tool then receives."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import Agent, RunError
from texoflow.project import Project
from texoflow.providers import FakeProvider, tool_call
from texoflow.runtime.schema import json_schema, problems, with_defaults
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


def test_a_default_deep_inside_must_be_a_number_that_can_be_saved(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs: {o: {type: object, properties: {c: {type: number, default: .nan}}}}
        nodes: {t: {type: transform, set: {c: $inputs.o.c}}}
        """
    )
    with pytest.raises(RunError, match="with their defaults is not plain JSON data"):
        flow.run(o={})
    assert flow.run(o={"c": 1}).ok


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


FIND = """
[tools.find]
function = "x:find"
[tools.find.input_schema]
q = { type = "string", required = false }
top = { type = "integer", default = 5 }
[tools.find.input_schema.filter]
required = false
properties = { lang = { default = "en" }, site = { type = "string", required = false } }
"""


@pytest.fixture
def find(project_copy: Path) -> list[Any]:
    """A tool with defaults in its schema; the list holds what it was called with."""
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + FIND, encoding="utf-8")
    return []


def finder(seen: list[Any]) -> dict[str, Any]:
    def find(**given: Any) -> dict[str, Any]:
        seen.append(given)
        return given

    return {"find": find}


@pytest.mark.parametrize(
    ("given", "received"),
    [
        ("input: {q: a}", {"q": "a", "top": 5}),
        ("input: {q: a, top: 3}", {"q": "a", "top": 3}),
        ("input: {q: a, filter: {}}", {"q": "a", "top": 5, "filter": {"lang": "en"}}),
        ("input: {q: null}", {"top": 5}),
        ("input: {}", {"top": 5}),
        ("", {"top": 5}),
    ],
)
def test_a_tool_gets_the_defaults_of_its_schema(
    make_flow: FlowFactory, find: list[Any], given: str, received: dict[str, Any]
) -> None:
    text = f"nodes:\n  f:\n    type: tool\n    tool: find\n    {given}\n"
    make_flow(text, tools=finder(find)).run().raise_for_status()
    assert find == [received]


def test_so_does_a_tool_that_a_model_calls(make_flow: FlowFactory, find: list[Any]) -> None:
    flow = make_flow(
        """
        nodes:
          a:
            type: agent
            agent: {name: A, description: d, task: t, model: fast, tools: [find]}
        """,
        provider=FakeProvider([tool_call("find", q="a"), "done"]),
        tools=finder(find),
    )
    flow.run().raise_for_status()
    assert find == [{"q": "a", "top": 5}]


def test_a_default_has_to_fit_its_own_schema(
    make_flow: FlowFactory, find: list[Any], project_copy: Path
) -> None:
    toml = project_copy / "texo.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text.replace("default = 5", 'default = "five"'), encoding="utf-8")
    flow = make_flow(
        """
        inputs: {o: {type: any}}
        nodes: {f: {type: tool, tool: find, input: $inputs.o}}
        """,
        tools=finder(find),
    )
    assert flow.run(o={"top": 3}).ok
    error = flow.run(o={}).error or ""
    assert "A default in the input_schema of tool 'find' does not fit: top should be" in error
    assert find == [{"top": 3}]


ASKER = {
    "name": "Asker",
    "description": "d",
    "task": "t",
    "model": "fast",
    "input_schema": {
        "q": {"type": "string"},
        "tone": {"type": "string", "default": "polite"},
        "note": {"type": "string", "required": False},
    },
}


def sent(provider: FakeProvider) -> Any:
    return json.loads(provider.calls[-1].messages[1].content)


@pytest.mark.parametrize("given", ["{q: $inputs.q}", "$inputs"])
def test_an_agent_in_a_workflow_gets_its_defaults(make_flow: FlowFactory, given: str) -> None:
    provider = FakeProvider(["ok"])
    flow = make_flow(
        f"""
        inputs: {{q: {{type: string}}}}
        nodes: {{a: {{type: agent, agent: {json.dumps(ASKER)}, input: {given}}}}}
        """,
        provider=provider,
    )
    flow.run(q="x").raise_for_status()
    assert sent(provider) == {"q": "x", "tone": "polite"}


def test_an_agent_that_was_handed_work_gets_its_defaults(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    file = project_copy / "agents" / "asker.agent.yaml"
    file.write_text(json.dumps({"version": 1, "id": "asker", **ASKER}), encoding="utf-8")
    provider = FakeProvider([tool_call("agent__asker", q="x"), "ok", "done"])
    flow = make_flow(
        """
        nodes:
          a:
            type: agent
            agent: {name: Lead, description: d, task: t, model: fast, delegates: [asker]}
        """,
        provider=provider,
    )
    flow.run().raise_for_status()
    assert json.loads(provider.calls[1].messages[1].content) == {"q": "x", "tone": "polite"}


def test_an_agents_default_has_to_fit_its_own_schema(project_copy: Path) -> None:
    body = {**ASKER, "input_schema": {"n": {"type": "integer", "default": "five"}}}
    agent = Agent(**body, project=Project.load(project_copy), provider=FakeProvider(["ok"]))
    with pytest.raises(RunError, match="A default in the input_schema of agent 'Asker'"):
        agent.run({})


@pytest.mark.parametrize(
    ("enum", "fits", "wrong"),
    [
        (["auto", 1, 2], ["auto", 1, 2], ["1", True, None]),
        (["a", "b", None], ["a", None], ["c", 0]),
        ([True, "maybe"], [True, "maybe"], [1, "yes"]),
        ([1, 2.5], [1, 2.5], [True, "1"]),
    ],
)
def test_an_enum_may_mix_kinds_of_values(enum: Any, fits: list[Any], wrong: list[Any]) -> None:
    spec = FieldSpec(enum=enum)
    assert [v for v in fits if problems(v, spec)] == []
    assert [v for v in wrong if not problems(v, spec)] == []


def test_a_model_is_told_every_kind_in_a_mixed_enum() -> None:
    schema = json_schema(FieldSpec(enum=["auto", 1, None]))
    assert schema == {"type": ["string", "integer", "null"], "enum": ["auto", 1, None]}
