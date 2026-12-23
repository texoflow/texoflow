"""What a mistake in a file is called, and how to fix it, in the words of the file."""

from __future__ import annotations

import pytest

from texoflow.errors import SpecError
from texoflow.spec import AgentSpec, FlowSpec, parse_yaml, validate

HEAD = "version: 1\nname: t\nnodes:\n"
LLM = "  a: {type: llm, model: fast, prompt: x, "

CASES = {
    "a whole agent without agent:": (
        "  a: {type: agent, task: x, model: fast}",
        ["'agent' is required.", "Unknown field 'model' at nodes.a.model."],
        "Add 'agent:' under nodes.a.",
    ),
    "a field missing in an inline agent": (
        "  a: {type: agent, agent: {name: A, description: B, task: x}}",
        ["'model' is required."],
        "Add 'model:' under nodes.a.agent.",
    ),
    "an agent that is a number": (
        "  a: {type: agent, agent: 7}",
        ["nodes.a.agent must be text."],
        "Write text, in quotes if it is a number or starts with a bracket.",
    ),
    "a step that is text": (
        "  a: hello",
        ["nodes.a must hold names with values."],
        "Write 'name: value' lines, indented under it.",
    ),
    "a step inside a map": (
        "  a: {type: map, over: $inputs.x, node: {type: tool, input: 1}}",
        ["'tool' is required."],
        "Add 'tool:' under nodes.a.node.",
    ),
    "a number in words": (
        LLM + "timeout_s: soon}",
        ["nodes.a.timeout_s must be a number."],
        "Write a number, like 30 or 0.5.",
    ),
    "a number too large": (
        LLM + "temperature: 9}",
        ["nodes.a.temperature must be at most 2."],
        "Use a number of at most 2.",
    ),
    "a number too small": (
        LLM + "timeout_s: -1}",
        ["nodes.a.timeout_s must be greater than 0."],
        "Use a number greater than 0.",
    ),
    "a word not in the list": (
        "  a: {type: merge, mode: dict}",
        ["nodes.a.mode must be 'object' or 'list'."],
        "Use one of these values.",
    ),
    "a list too short": (
        "  a: {type: router, agents: [x]}",
        ["nodes.a.agents needs at least 2 entries."],
        "Add what is missing.",
    ),
    "an edge with one end": (
        "  a: {type: merge}\nedges: [[a]]",
        ["edges.0 needs two steps."],
        "Write an edge like [first, second].",
    ),
    "an edge with three": (
        "  a: {type: merge}\nedges: [[a, b, c]]",
        ["edges.0 joins more than two steps."],
        "Write one edge for each pair: [a, b] and [b, c].",
    ),
    "a name with a space": (
        "  a b: {type: merge}",
        ["nodes.a b: id 'a b' must start with a letter and use only letters, digits and '_'."],
        "Rename it, like support_reply.",
    ),
}


@pytest.mark.parametrize(("text", "messages", "fix"), CASES.values(), ids=CASES.keys())
def test_mistakes_in_plain_words(text: str, messages: list[str], fix: str) -> None:
    with pytest.raises(SpecError) as caught:
        validate(FlowSpec, parse_yaml(HEAD + text))
    found = caught.value.diagnostics
    assert [d.message for d in found] == messages
    assert found[0].fix == fix
    assert all(d.line is not None for d in found)


@pytest.mark.parametrize(
    ("text", "fix"),
    [
        ("  a: {type: tool, tol: x}", "Did you mean 'tool'? A step of type tool takes: "),
        ("  a: {type: agent, agent: {modle: fast}}", "Did you mean 'model'?"),
        ("  a: {type: merge}\nedge: []", "Did you mean 'edges'?"),
    ],
)
def test_a_misspelled_field_gets_the_name_that_fits_there(text: str, fix: str) -> None:
    with pytest.raises(SpecError) as caught:
        validate(FlowSpec, parse_yaml(HEAD + text))
    assert any(fix in d.fix for d in caught.value.diagnostics)


def test_a_misspelled_field_of_an_agent_file() -> None:
    with pytest.raises(SpecError, match="Did you mean 'model'"):
        validate(AgentSpec, parse_yaml("version: 1\nid: a\nname: A\nmodle: fast\n"))


def test_plain_data_gets_the_same_paths() -> None:
    """The Studio checks what the editor sends, which never was a file."""
    data = {"version": 1, "name": "t", "nodes": {"a": {"type": "merge", "mode": "dict"}}}
    with pytest.raises(SpecError, match=r"nodes\.a\.mode must be 'object' or 'list'"):
        validate(FlowSpec, data)


@pytest.mark.parametrize(
    "text",
    [
        LLM + "temperature: horse-battery, retry: horse-battery}",
        "  a: {type: http, url: 'https://x.example.com', body: {password: $horse-battery}}",
        "  a: {type: http, url: 'https://x.example.com', body: {password: !horse-battery }}",
        "  a: {type: merge}\npermissions: {network: ['https://me:horse-battery@example.com']}",
        "  a: {type: merge}\npermissions: {files: {read: ['/horse-battery']}}",
        "  a: {type: merge, mode: horse-battery}",
    ],
)
def test_values_are_never_repeated(text: str) -> None:
    """A mistyped value may be a password; unlike most keys, nothing marks it as one."""
    with pytest.raises(SpecError) as caught:
        validate(FlowSpec, parse_yaml(HEAD + text))
    assert "horse" not in str(caught.value)


def test_a_key_as_a_step_name_is_masked() -> None:
    key = "sk-proj-" + "a1B2" * 10
    with pytest.raises(SpecError) as caught:
        validate(FlowSpec, parse_yaml(f"{HEAD}  {key}: {{type: llm}}"))
    assert key not in str(caught.value)
