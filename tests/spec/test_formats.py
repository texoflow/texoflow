"""File-format validation: every node type, and plain-language errors for bad files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from texoflow.errors import Diagnostic, SpecError
from texoflow.runtime.schema import problems
from texoflow.spec import FlowSpec, json_schema, load_agent, load_flow, parse_yaml, validate
from texoflow.spec.agent import AgentSpec
from texoflow.spec.common import Ref, iter_refs, parse_ref
from texoflow.spec.fields import FieldSpec, compatible
from texoflow.spec.nodes import NODE_CLASSES
from texoflow.spec.yamlio import MAX_FILE_BYTES

BASE = "version: 1\nname: demo\n"


def flow_errors(text: str) -> list[Diagnostic]:
    with pytest.raises(SpecError) as exc:
        validate(FlowSpec, parse_yaml(text, Path("demo.flow.yaml")), Path("demo.flow.yaml"))
    return exc.value.diagnostics


def one_error(text: str) -> Diagnostic:
    found = flow_errors(text)
    assert len(found) == 1, [d.render() for d in found]
    return found[0]


NODE_EXAMPLES: dict[str, dict[str, Any]] = {
    "agent": {"type": "agent", "agent": "writer", "input": {"notes": "$inputs.topic"}},
    "router": {"type": "router", "agents": ["a", "b"], "rules": [{"when": "x", "agent": "a"}]},
    "parallel": {"type": "parallel", "input": "$inputs.topic"},
    "merge": {"type": "merge", "mode": "list"},
    "loop": {"type": "loop", "max_rounds": 2, "nodes": {"w": {"type": "input"}}},
    "llm": {"type": "llm", "model": "fast", "prompt": "Hi", "temperature": 0.2},
    "tool": {"type": "tool", "tool": "web_search"},
    "http": {"type": "http", "url": "https://x.example", "auth": {"secret": "x"}},
    "branch": {"type": "branch", "cases": [{"when": "true", "goto": "a"}], "default": "b"},
    "map": {"type": "map", "over": "$a.items", "node": {"type": "transform", "set": "$item"}},
    "transform": {"type": "transform", "template": "Hi {{ name }}"},
    "human_approval": {"type": "human_approval", "message": "OK?", "on_reject": "continue"},
    "input": {"type": "input"},
    "output": {"type": "output", "values": {"reply": "$a.text"}},
}


def test_examples_cover_every_node_type() -> None:
    assert set(NODE_EXAMPLES) == set(NODE_CLASSES)


@pytest.mark.parametrize("kind", sorted(NODE_EXAMPLES))
def test_every_node_type_validates(kind: str) -> None:
    flow = FlowSpec.model_validate(
        {"version": 1, "name": "demo", "nodes": {"n": NODE_EXAMPLES[kind]}}
    )
    assert isinstance(flow.nodes["n"], NODE_CLASSES[kind])


def test_inline_agent_node() -> None:
    spec = {
        "type": "agent",
        "agent": {"name": "Quick", "description": "One-off.", "task": "Say hi.", "model": "fast"},
    }
    flow = FlowSpec.model_validate({"version": 1, "name": "demo", "nodes": {"n": spec}})
    node = flow.nodes["n"]
    assert node.type == "agent"
    assert not isinstance(node.agent, str)
    assert node.agent.limits.max_steps == 8


# ------------------------------------------------------------- plain errors


def test_unknown_field_suggests_the_right_name() -> None:
    err = one_error(
        BASE
        + "nodes:\n  a:\n    type: llm\n    model: fast\n    prompt: Hi\n    ouput_schema: {}\n"
    )
    assert err.message == "Unknown field 'ouput_schema' at nodes.a.ouput_schema."
    assert "Did you mean 'output_schema'?" in err.fix
    assert err.line == 8
    assert err.node == "a"


def test_unknown_node_type_lists_types_and_suggests() -> None:
    err = one_error(BASE + "nodes:\n  a:\n    type: lmm\n")
    assert err.message == "Unknown node type 'lmm'."
    assert "Did you mean 'llm'?" in err.fix
    assert "human_approval" in err.fix


def test_node_without_type() -> None:
    err = one_error(BASE + "nodes:\n  a:\n    model: fast\n")
    assert err.message == "Node has no 'type'."
    assert err.fix.startswith("Add 'type:'")


def test_missing_required_field_names_its_parent() -> None:
    err = one_error(BASE + "nodes:\n  a:\n    type: llm\n    model: fast\n")
    assert err.message == "'prompt' is required."
    assert err.fix == "Add 'prompt:' under nodes.a."


def test_wrong_version() -> None:
    err = one_error("version: 2\nname: demo\nnodes:\n  a: {type: input}\n")
    assert err.message == "Unsupported file version."
    assert err.fix == "Use 'version: 1'."
    assert err.line == 1


def test_missing_version_and_nodes_reported_together() -> None:
    found = flow_errors("name: demo\n")
    assert {d.message for d in found} == {"'version' is required.", "'nodes' is required."}


@pytest.mark.parametrize(
    ("node_id", "fragment"),
    [
        ("Bad-Id", "must start with a letter"),
        ("if", "reserved word"),
        ("inputs", "reserved word"),
        ("a" * 65, "longer than 64"),
    ],
)
def test_bad_node_ids(node_id: str, fragment: str) -> None:
    err = one_error(BASE + f"nodes:\n  {node_id}: {{type: input}}\n")
    assert fragment in err.message


def test_input_names_cannot_start_with_underscore() -> None:
    err = one_error(BASE + "inputs:\n  _secret: {type: string}\nnodes:\n  a: {type: input}\n")
    assert "must start with a letter" in err.message


def test_transform_needs_exactly_one_of_template_or_set() -> None:
    err = one_error(BASE + "nodes:\n  a: {type: transform}\n")
    assert "exactly one of 'template' or 'set'" in err.message


def test_accept_risk_needs_a_written_reason() -> None:
    err = one_error(BASE + "nodes:\n  a: {type: input}\naccept_risk: {trifecta: ok}\n")
    assert "at least 20 characters" in err.message


def test_bad_reference_is_explained() -> None:
    err = one_error(BASE + "nodes:\n  a:\n    type: parallel\n    input: $not-valid\n")
    assert "not a valid reference" in err.message
    assert "$$" in err.fix


def test_field_items_only_on_arrays() -> None:
    err = one_error(
        BASE + "inputs:\n  x: {type: string, items: {type: string}}\nnodes:\n  a: {type: input}\n"
    )
    assert "'items' is only allowed on arrays" in err.message


def test_limits_out_of_range() -> None:
    err = one_error(BASE + "nodes:\n  a: {type: input}\nlimits: {max_steps: 0}\n")
    assert "limits.max_steps" in err.message


def test_render_shows_file_line_node_and_fix() -> None:
    err = one_error(BASE + "nodes:\n  a:\n    type: lmm\n")
    text = err.render()
    assert text.startswith("demo.flow.yaml:4: error: node 'a': Unknown node type 'lmm'.")
    assert "\n  Fix: " in text


def test_spec_error_message_lists_every_problem() -> None:
    with pytest.raises(SpecError) as exc:
        validate(FlowSpec, parse_yaml("name: demo\n"))
    assert str(exc.value).count("error:") == 2


# ---------------------------------------------------------- unsafe YAML


def test_python_tags_are_never_constructed() -> None:
    text = (
        BASE
        + "description: !!python/object/apply:os.system ['echo hacked']\n"
        + "nodes:\n  a: {type: input}\n"
    )
    with pytest.raises(SpecError) as exc:
        parse_yaml(text)
    assert "tags" in exc.value.message
    assert exc.value.diagnostic.line == 3


def test_custom_tags_rejected() -> None:
    with pytest.raises(SpecError, match="YAML tags"):
        parse_yaml(BASE + "description: !secret openai\n")


def test_anchors_and_aliases_rejected() -> None:
    text = "a: &x [1, 2]\nb: *x\n"
    with pytest.raises(SpecError) as exc:
        parse_yaml(text)
    assert "anchors and aliases" in exc.value.message
    assert exc.value.diagnostic.line == 1


def test_billion_laughs_rejected_quickly() -> None:
    lines = ['a: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    for i, name in enumerate("bcdefghi"):
        prev = "abcdefghi"[i]
        lines.append(f"{name}: &{name} [{', '.join(['*' + prev] * 9)}]")
    with pytest.raises(SpecError, match="anchors and aliases"):
        parse_yaml("\n".join(lines) + "\n")


def test_duplicate_keys_rejected() -> None:
    with pytest.raises(SpecError) as exc:
        parse_yaml("name: a\nname: b\n")
    assert exc.value.message == "Invalid YAML: A key appears twice in the same mapping."


def test_syntax_error_has_a_line() -> None:
    with pytest.raises(SpecError) as exc:
        parse_yaml("version: 1\nnodes:\n  a: [unclosed\n")
    assert exc.value.message.startswith("Invalid YAML")
    assert exc.value.diagnostic.line is not None


@pytest.mark.parametrize("value", ["-_", "+__", "0x_", "-0b_", "2026-13-01", "2026-02-30"])
def test_a_value_that_is_no_number_and_no_date_has_a_line(value: str) -> None:
    with pytest.raises(SpecError) as exc:
        parse_yaml(f"version: 1\nnodes:\n  a: [1, {value}]\n")
    assert "looks like a number or a date" in exc.value.message
    assert "quotes" in exc.value.diagnostic.fix
    assert exc.value.diagnostic.line == 3
    assert parse_yaml(f"a: '{value}'\n") == {"a": value}


def test_document_must_be_a_mapping() -> None:
    with pytest.raises(SpecError, match="must be a YAML mapping"):
        parse_yaml("- just\n- a list\n")


def test_size_limit(tmp_path: Path) -> None:
    path = tmp_path / "big.flow.yaml"
    path.write_text("a: " + "x" * (MAX_FILE_BYTES + 1), encoding="utf-8")
    with pytest.raises(SpecError) as exc:
        load_flow(path)
    assert "the limit is" in exc.value.message
    with pytest.raises(SpecError, match="larger than 256 KiB"):
        parse_yaml("a: " + "x" * (MAX_FILE_BYTES + 1))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="File not found"):
        load_flow(tmp_path / "nope.flow.yaml")


def test_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "latin.flow.yaml"
    path.write_bytes("name: caf\xe9\n".encode("latin-1"))
    with pytest.raises(SpecError, match="not valid UTF-8"):
        load_flow(path)


def test_utf8_bom_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "bom.flow.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + (BASE + "nodes:\n  a: {type: input}\n").encode())
    assert load_flow(path).model.name == "demo"


@pytest.mark.parametrize(
    "text",
    [
        "a: " + "[" * 120_000 + "]" * 120_000 + "\n",  # close to the size limit
        "".join(f"{'  ' * i}k{i}:\n" for i in range(80)) + "  " * 80 + "v: 1\n",
    ],
    ids=["brackets", "indentation"],
)
def test_deep_nesting_is_rejected_quickly(text: str) -> None:
    import time

    start = time.perf_counter()
    with pytest.raises(SpecError, match="nested more than 64 levels"):
        parse_yaml(text)
    # The scanner reads ahead a fixed amount (about 0.5 s plain, more under coverage tracing);
    # an input near the size limit must still stop early, so growth with size would fail here.
    assert time.perf_counter() - start < 5.0


def test_brackets_inside_quotes_and_comments_do_not_count() -> None:
    text = "a: '" + "[" * 100 + '\'\nb: "{{{{"  # ' + "[" * 100 + "\nc: 1\n"
    assert parse_yaml(text)["c"] == 1


def test_moderate_nesting_still_parses() -> None:
    assert parse_yaml("a: " + "[" * 30 + "1" + "]" * 30 + "\n")["a"]


def test_dates_become_text() -> None:
    tree = parse_yaml(BASE + "description: 2026-12-19\nnodes:\n  a: {type: input}\n")
    assert validate(FlowSpec, tree).description == "2026-12-19"


# ----------------------------------------------------------------- agents


def test_agent_id_must_match_file_name(tmp_path: Path) -> None:
    path = tmp_path / "writer.agent.yaml"
    path.write_text(
        "version: 1\nid: author\nname: W\ndescription: d\ntask: t\nmodel: fast\n", encoding="utf-8"
    )
    with pytest.raises(SpecError) as exc:
        load_agent(path)
    assert "does not match the file name" in exc.value.message
    assert "author.agent.yaml" in exc.value.fix
    assert exc.value.diagnostic.line == 2


def test_agent_colour_must_be_a_thread_colour() -> None:
    data = {"version": 1, "id": "a", "name": "A", "description": "d", "task": "t", "model": "m"}
    with pytest.raises(ValueError, match="color"):
        AgentSpec.model_validate({**data, "color": "#ff00ff"})


def test_an_agent_can_name_one_of_the_studios_icons() -> None:
    data = {"version": 1, "id": "a", "name": "A", "description": "d", "task": "t", "model": "m"}
    assert AgentSpec.model_validate(data).icon is None
    assert AgentSpec.model_validate({**data, "icon": "pen"}).icon == "pen"
    with pytest.raises(ValueError, match="icon"):
        AgentSpec.model_validate({**data, "icon": "https://example.com/me.png"})


def test_agent_output_type_defaults_to_text() -> None:
    data = {"version": 1, "id": "a", "name": "A", "description": "d", "task": "t", "model": "m"}
    agent = AgentSpec.model_validate(data)
    assert agent.output_type().lookup(("text",)) == FieldSpec(type="string")


# --------------------------------------------------------- refs and fields


def test_parse_ref() -> None:
    assert parse_ref("$classify.category") == Ref("classify", ("category",))
    assert parse_ref("$route") == Ref("route", ())
    assert parse_ref("plain text") is None
    assert parse_ref("$$5.00") is None
    assert str(Ref("a", ("b", "0"))) == "$a.b.0"
    with pytest.raises(ValueError, match="not a valid reference"):
        parse_ref("$ space")


def test_iter_refs_finds_nested_references() -> None:
    value = {"a": "$x.y", "b": ["$z", {"c": "literal"}], "d": 3}
    assert sorted(str(r) for r in iter_refs(value)) == ["$x.y", "$z"]


def test_field_kind_inference() -> None:
    assert FieldSpec(enum=["a", "b"]).kind == "string"
    assert FieldSpec(enum=[1, 2]).kind == "integer"
    assert FieldSpec(enum=[1.5]).kind == "number"
    assert FieldSpec(enum=[True]).kind == "boolean"
    assert FieldSpec(enum=[None]).kind == "any"
    assert FieldSpec(enum=[1, 2.5]).kind == "number"
    assert FieldSpec(enum=["auto", 1]).kind == "any"  # not the type of the first alone
    assert FieldSpec(enum=["a", None]).kind == "any"
    assert FieldSpec(items=FieldSpec(type="string")).kind == "array"
    assert FieldSpec(properties={}).kind == "object"
    assert FieldSpec().kind == "any"


def test_field_lookup() -> None:
    spec = FieldSpec(
        properties={
            "sources": FieldSpec(items=FieldSpec(type="string")),
            "meta": FieldSpec(type="any"),
        }
    )
    assert spec.lookup(("sources", "0")) == FieldSpec(type="string")
    assert spec.lookup(("meta", "anything")) is None
    assert FieldSpec(type="array").lookup(("0",)) is None
    with pytest.raises(KeyError):
        spec.lookup(("missing",))
    with pytest.raises(KeyError):
        FieldSpec(type="string").lookup(("x",))


@pytest.mark.parametrize(
    ("produced", "expected", "ok"),
    [
        (None, FieldSpec(type="string"), True),
        (FieldSpec(type="integer"), FieldSpec(type="number"), True),
        (FieldSpec(type="number"), FieldSpec(type="integer"), False),
        (FieldSpec(type="string"), FieldSpec(type="boolean"), False),
        (FieldSpec(type="any"), FieldSpec(type="boolean"), True),
        (
            FieldSpec(items=FieldSpec(type="string")),
            FieldSpec(items=FieldSpec(type="integer")),
            False,
        ),
        (
            FieldSpec(items=FieldSpec(type="string")),
            FieldSpec(items=FieldSpec(type="string")),
            True,
        ),
    ],
)
def test_compatible(produced: FieldSpec | None, expected: FieldSpec, ok: bool) -> None:
    assert compatible(produced, expected) is ok


@pytest.mark.parametrize(
    ("value", "spec", "ok"),
    [
        ("a", FieldSpec(type="string"), True),
        (1, FieldSpec(type="string"), False),
        (True, FieldSpec(type="integer"), False),
        (1, FieldSpec(type="number"), True),
        ("c", FieldSpec(enum=["a", "b"]), False),
        (None, FieldSpec(type="string"), False),
        (None, FieldSpec(type="string", required=False), True),
        ([], FieldSpec(type="array"), True),
        ({}, FieldSpec(type="object"), True),
        (object(), FieldSpec(), True),
    ],
)
def test_whether_a_value_fits_its_field(value: object, spec: FieldSpec, ok: bool) -> None:
    assert (not problems(value, spec)) is ok


# ------------------------------------------------------------- JSON Schema


@pytest.mark.parametrize("kind", ["flow", "agent", "test", "project", "layout"])
def test_json_schema_exports(kind: str) -> None:
    import json

    schema = json_schema(kind)  # type: ignore[arg-type]
    assert schema["$schema"].endswith("2020-12/schema")
    assert schema["title"].startswith(f"Texo Flow {kind} file")
    json.dumps(schema)  # serialisable


def test_flow_schema_lists_every_node_type() -> None:
    import json

    text = json.dumps(json_schema("flow"))
    for kind in NODE_CLASSES:
        assert f'"const": "{kind}"' in text or f'"{kind}"' in text
    assert '"from"' in text  # aliases are used in the schema


def test_escaped_surrogate_pairs_become_real_characters() -> None:
    tree = parse_yaml(
        '{"version": 1, "name": "demo", "description": "\\ud83d\\ude00", '
        '"nodes": {"a": {"type": "input"}}}'
    )
    assert validate(FlowSpec, tree).description == "\U0001f600"


def test_lone_surrogate_is_a_plain_error() -> None:
    tree = parse_yaml(
        '{"version": 1, "name": "demo", "description": "\\ud800", '
        '"nodes": {"a": {"type": "input"}}}'
    )
    with pytest.raises(SpecError, match="invalid character"):
        validate(FlowSpec, tree)
