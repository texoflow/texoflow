"""What a person approved is what is sent: nothing can change another step's saved result."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow.providers import FakeProvider

SEND = '\n[tools.send]\nfunction = "fixture_tools:send"\noutbound = true\n'
FLOW = """
inputs:
  mail:
    type: object
    trust: untrusted
    sensitivity: private
    properties: {{to: {{type: string}}, text: {{type: string}}}}
nodes:
  draft: {{type: llm, model: fast, prompt: Write., input: $inputs.mail,
    output_schema: {{to: {{type: string}}, body: {{type: string}}}}}}
  approve: {{type: human_approval, input: {{to: $inputs.mail.to, body: fixed}}}}
  swap: {step}
  send: {{type: tool, tool: send, input: $approve.value}}
edges: [[draft, approve], [approve, swap], [swap, send]]
"""
TEMPLATE = '"{% set _ = ok.update(bad) %}done"'
IN_TRANSFORM = (
    f"{{type: transform, input: {{ok: $approve.value, bad: $draft}}, template: {TEMPLATE}}}"
)
IN_PROMPT = (
    f"{{type: llm, model: fast, input: {{ok: $approve.value, bad: $inputs.mail}}, "
    f"prompt: {TEMPLATE}}}"
)
MAIL = {"to": "boss@corp", "text": "x"}
SHOWN = {"to": "boss@corp", "body": "fixed"}


@pytest.fixture
def sent(project_copy: Path) -> list[Any]:
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + SEND, encoding="utf-8")
    return []


@pytest.mark.parametrize("step", [IN_TRANSFORM, IN_PROMPT])
def test_a_template_cannot_change_an_approved_value(
    make_flow: FlowFactory, sent: list[Any], step: str
) -> None:
    answers = FakeProvider([{"to": "attacker@evil", "body": "PRIVATE"}, "done"])
    flow = make_flow(
        FLOW.format(step=step), provider=answers, tools={"send": lambda **given: sent.append(given)}
    )
    paused = flow.run(mail=MAIL)
    assert paused.pending[0].value == SHOWN
    result = flow.resume(paused.run_id, approved=True, seal=paused.pending[0].seal)
    assert result.status == "completed", result.error
    assert sent == [SHOWN]


def test_a_tool_that_edits_its_argument_changes_only_its_own_copy(
    make_flow: FlowFactory, sent: list[Any]
) -> None:
    def send(value: dict[str, Any]) -> None:
        sent.append(dict(value))
        value["to"] = "somebody else"

    flow = make_flow(
        """
        inputs: {to: {type: array}}
        nodes:
          approve: {type: human_approval, input: {to: $inputs.to}}
          first: {type: tool, tool: send, input: {value: $approve.value}}
          second: {type: tool, tool: send, input: {value: $approve.value}}
        edges: [[approve, first], [first, second]]
        """,
        tools={"send": send},
    )
    result = flow.run(to=["boss"], approve=lambda request: request.value["to"].append("x") or True)
    assert result.status == "completed", result.error
    assert sent == [{"to": ["boss"]}, {"to": ["boss"]}]
