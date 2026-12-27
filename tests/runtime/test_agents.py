"""The agent tool loop, delegation, the router, and ``Agent`` used on its own."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.runtime.conftest import FlowFactory
from texoflow import Agent
from texoflow.errors import BudgetError, SpecError
from texoflow.providers import ChatRequest, ChatResponse, FakeProvider, tool_call

RESEARCH = """
inputs:
  q: {{type: string}}
outputs:
  answer: {{type: string, from: $research.answer}}
nodes:
  research:
    type: agent
    agent: researcher
    input: {{question: $inputs.q}}
{extra}
"""
FINAL = {"answer": "Done.", "sources": ["a"]}


def _research(extra: str = "") -> str:
    return RESEARCH.format(extra="\n".join("    " + line for line in extra.splitlines()))


def _unwrap(content: str) -> str:
    """The JSON inside an ``<untrusted>`` block (results of untrusted tools are tagged)."""
    match = re.fullmatch(r'<untrusted source="[^"]*">\n(.*)\n</untrusted>', content, re.S)
    return match.group(1) if match else content


def _tool_messages(request: ChatRequest) -> list[Any]:
    return [json.loads(_unwrap(m.content)) for m in request.messages if m.role == "tool"]


def test_agent_uses_a_tool_then_answers(make_flow: FlowFactory) -> None:
    searched: list[str] = []

    def web_search(query: str) -> dict[str, list[str]]:
        searched.append(query)
        return {"results": ["r1"]}

    fake = FakeProvider([tool_call("web_search", query="tea"), FINAL])
    flow = make_flow(_research(), provider=fake, tools={"web_search": web_search})
    result = flow.run(q="tea?")
    assert result.outputs == {"answer": "Done."}
    assert searched == ["tea"]
    assert _tool_messages(fake.calls[1]) == [{"results": ["r1"]}]
    (raw,) = [m.content for m in fake.calls[1].messages if m.role == "tool"]
    assert raw.startswith('<untrusted source="tool web_search">')  # web_search is untrusted
    meta = result.nodes["research"].meta
    assert meta["steps"] == 2
    assert meta["tool_calls"] == [{"tool": "web_search", "arguments": {"query": "tea"}, "ok": True}]


def test_tools_the_agent_does_not_list_are_never_run(make_flow: FlowFactory) -> None:
    called: list[str] = []
    fake = FakeProvider([tool_call("delete_everything", path="/"), FINAL])
    flow = make_flow(_research(), provider=fake, tools={"web_search": called.append})
    assert flow.run(q="x").status == "completed"
    assert called == []
    (message,) = _tool_messages(fake.calls[1])
    assert "not allowed" in message["error"]


def test_a_node_can_narrow_an_agents_tools(make_flow: FlowFactory) -> None:
    read: list[str] = []
    fake = FakeProvider([tool_call("read_url", url="https://x.example"), FINAL])
    flow = make_flow(
        _research("tools: [web_search]"),
        provider=fake,
        tools={"read_url": read.append},
    )
    assert flow.run(q="x").status == "completed"
    assert [t.name for t in fake.calls[0].tools] == ["web_search"]
    assert read == []


def test_tool_errors_go_back_to_the_model(make_flow: FlowFactory) -> None:
    def web_search(query: str) -> dict[str, Any]:
        raise ConnectionError("search is down")

    fake = FakeProvider([tool_call("web_search", query="x"), FINAL])
    flow = make_flow(_research(), provider=fake, tools={"web_search": web_search})
    assert flow.run(q="x").status == "completed"
    (message,) = _tool_messages(fake.calls[1])
    # The model sees only the error type: exception text could contain a key from a URL.
    assert message == {"error": "Tool 'web_search' failed (ConnectionError)."}
    assert "search is down" not in json.dumps([m.content for m in fake.calls[1].messages])


def test_agent_stops_at_max_steps(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: tool_call("web_search", query="again"))
    flow = make_flow(
        _research("limits: {max_steps: 2}"),
        provider=fake,
        tools={"web_search": lambda query: {"results": []}},
    )
    result = flow.run(q="x")
    assert result.status == "failed"
    assert "used all 2 steps" in (result.error or "")
    assert len(fake.calls) == 2


def test_agent_cost_cap(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: tool_call("web_search", query="x"), cost_per_call=0.06)
    flow = make_flow(_research(), provider=fake, tools={"web_search": lambda query: {}})
    result = flow.run(q="x")
    assert result.status == "failed"
    assert "cost limit for agent 'Researcher' ($0.1000)" in (result.error or "")
    assert len(fake.calls) == 2


def test_agent_output_schema_repair(make_flow: FlowFactory) -> None:
    fake = FakeProvider(["Here you go: Done.", FINAL])
    flow = make_flow(_research(), provider=fake)
    assert flow.run(q="x").outputs == {"answer": "Done."}
    assert "did not match the required format" in fake.calls[1].messages[-1].content


def _write_agent(root: Path, agent_id: str, delegates: list[str], **extra: Any) -> None:
    lines = [
        "version: 1",
        f"id: {agent_id}",
        f"name: {agent_id.upper()}",
        f"description: Agent {agent_id}.",
        "task: Help.",
        "model: fast",
        f"delegates: [{', '.join(delegates)}]",
    ]
    lines += [f"{k}: {v}" for k, v in extra.items()]
    (root / "agents" / f"{agent_id}.agent.yaml").write_text("\n".join(lines) + "\n", "utf-8")


def _delegating(request: ChatRequest) -> ChatResponse | str:
    delegates = [t.name for t in request.tools if t.name.startswith("agent__")]
    already = any(m.role == "tool" for m in request.messages)
    if delegates and not already:
        return tool_call(delegates[0], request="please help")
    return "done by " + request.messages[0].content.split(".")[0].removeprefix("You are ")


def test_delegation_is_capped_at_three_levels(make_flow: FlowFactory, project_copy: Path) -> None:
    for agent_id, nxt in [("a", "b"), ("b", "c"), ("c", "d"), ("d", "e"), ("e", "")]:
        _write_agent(project_copy, agent_id, [nxt] if nxt else [])
    fake = FakeProvider(_delegating)
    flow = make_flow(
        """
        outputs:
          text: {type: string, from: $lead.text}
        nodes:
          lead: {type: agent, agent: a, input: start}
        """,
        provider=fake,
    )
    result = flow.run()
    assert result.status == "completed"
    asked = [c.messages[0].content.split(".")[0] for c in fake.calls]
    assert sorted(set(asked)) == ["You are A", "You are B", "You are C", "You are D"]
    deepest = next(c for c in fake.calls if c.messages[0].content.startswith("You are D"))
    assert deepest.tools == ()  # at depth 3, no further delegates are offered
    assert result.outputs == {"text": "done by A"}


def test_delegation_limit(make_flow: FlowFactory, project_copy: Path) -> None:
    _write_agent(project_copy, "lead", ["helper"], limits="{max_delegations: 1}")
    _write_agent(project_copy, "helper", [])
    script = [
        tool_call("agent__helper", request="one"),
        "helper answer",
        tool_call("agent__helper", call_id="call_2", request="two"),
        "final",
    ]
    fake = FakeProvider(script)
    flow = make_flow("nodes:\n  lead: {type: agent, agent: lead, input: go}\n", provider=fake)
    result = flow.run()
    assert result.status == "completed"
    assert len(fake.calls) == 4
    second = _tool_messages(fake.calls[3])[-1]
    assert second == {"error": "The delegation limit (1) is reached."}


ROUTER = """
inputs:
  ticket: {{type: string}}
  category: {{type: string}}
outputs:
  reply: {{type: string, from: $route.reply}}
nodes:
  route:
    type: router
    agents: [billing_agent, tech_agent]
    input: {{ticket: $inputs.ticket}}
{extra}
"""


def _router(extra: str) -> str:
    return ROUTER.format(extra="\n".join("    " + line for line in extra.splitlines()))


def test_router_by_rule(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"reply": "Refunded."}])
    flow = make_flow(
        _router(
            "rules:\n  - {when: $inputs.category == 'billing', agent: billing_agent}\n"
            "default: tech_agent"
        ),
        provider=fake,
    )
    result = flow.run(ticket="charged twice", category="billing")
    assert result.outputs == {"reply": "Refunded."}
    meta = result.nodes["route"].meta
    assert (meta["agent"], meta["chosen_by"]) == ("billing_agent", "rule")
    assert len(fake.calls) == 1  # no model was asked to choose


def test_router_by_model_reading_descriptions(make_flow: FlowFactory) -> None:
    fake = FakeProvider(
        [{"agent": "tech_agent", "reason": "a crash"}, {"reply": "Restart it.", "severity": "low"}]
    )
    flow = make_flow(_router(""), provider=fake)
    result = flow.run(ticket="app crashes", category="?")
    assert result.outputs == {"reply": "Restart it."}
    assert result.nodes["route"].meta["chosen_by"] == "model"
    choosing = fake.calls[0].messages[0].content
    assert "billing_agent: Billing agent. Answers questions about charges" in choosing
    assert "tech_agent: Technical agent. Diagnoses bugs" in choosing


@pytest.mark.parametrize(
    "answer", [{"agent": "tech_agent"}, {"agent": "tech_agent", "reason": None}]
)
def test_a_router_may_give_no_reason(make_flow: FlowFactory, answer: dict[str, Any]) -> None:
    fake = FakeProvider([answer, {"reply": "Restart it.", "severity": "low"}])
    result = make_flow(_router(""), provider=fake).run(ticket="app crashes", category="?")
    assert result.raise_for_status().nodes["route"].meta["reason"] == ""


def test_router_falls_back_to_default(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"agent": "nobody"}, "still wrong", {"reply": "Default reply."}])
    flow = make_flow(_router("default: billing_agent"), provider=fake)
    result = flow.run(ticket="?", category="?")
    assert result.outputs == {"reply": "Default reply."}
    assert result.nodes["route"].meta["chosen_by"] == "default"


def test_router_without_a_choice_fails_clearly(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"agent": "nobody"}, {"agent": "nobody"}])
    flow = make_flow(_router(""), provider=fake)
    result = flow.run(ticket="?", category="?")
    assert result.status == "failed"
    assert "could not choose an agent" in (result.error or "")


# ------------------------------------------------------------ Agent on its own


def test_agent_used_alone_without_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    fake = FakeProvider([{"claims": ["the moon is cheese"]}])
    reviewer = Agent(
        name="Reviewer",
        description="Checks drafts for factual errors.",
        task="List each unsupported claim.",
        model="any-model",
        output_schema={"claims": {"type": "array", "items": {"type": "string"}}},
        provider=fake,
    )
    result = reviewer.run("The moon is cheese.")
    assert result.output == {"claims": ["the moon is cheese"]}
    assert result.steps == 1
    assert fake.calls[0].model == "any-model"
    assert fake.calls[0].messages[1].content == "The moon is cheese."


def test_agent_load_and_run_with_keyword_input(project_copy: Path) -> None:
    # A copy: with a daily limit set, a run records its spend in the project's .texo/.
    fake = FakeProvider([FINAL])
    researcher = Agent.load(project_copy / "agents" / "researcher.agent.yaml", provider=fake)
    result = researcher.run(question="What changed?")
    assert result.output == FINAL
    assert json.loads(fake.calls[0].messages[1].content) == {"question": "What changed?"}
    assert fake.calls[0].model == "gpt-4.1"  # 'smart' from the fixture's texo.toml


def test_agent_save_then_load(tmp_path: Path) -> None:
    reviewer = Agent(
        name="Reviewer",
        description="Checks drafts for factual errors.",
        task="List each unsupported claim.",
        model="smart",
    )
    path = reviewer.save(tmp_path / "agents" / "reviewer.agent.yaml")
    assert path.read_text(encoding="utf-8").startswith("version: 1\nid: reviewer\nname: Reviewer\n")
    again = Agent.load(path, provider=FakeProvider())
    assert again.body == reviewer.body


def test_an_agent_in_code_with_permissions(tmp_path: Path) -> None:
    agent = Agent(
        name="Reader",
        description="Reads.",
        task="Read.",
        model="smart",
        permissions={"network": ["example.com"]},
    )
    assert agent.body.permissions.network == ["example.com"]
    path = agent.save(tmp_path / "agents" / "reader.agent.yaml")
    assert Agent.load(path).body.permissions == agent.body.permissions


def test_saving_a_loaded_agent_keeps_its_comments(project_copy: Path) -> None:
    path = project_copy / "agents" / "researcher.agent.yaml"
    researcher = Agent.load(path)
    researcher.body.task = "Answer with 2 sources."
    researcher.save()
    text = path.read_text(encoding="utf-8")
    assert "task: Answer with 2 sources.\n" in text
    assert "# shown on the card; routers read it" in text


def test_agent_file_name_must_end_in_agent_yaml(tmp_path: Path) -> None:
    agent = Agent(name="A", description="d", task="t", model="m")
    with pytest.raises(Exception, match=r"must end in \.agent\.yaml"):
        agent.save(tmp_path / "a.yaml")


def test_invalid_agent_fields_are_spec_errors() -> None:
    with pytest.raises(SpecError, match="color"):
        Agent(name="A", description="d", task="t", model="m", color="neon")


def test_agent_alone_respects_max_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    agent = Agent(
        name="Looper",
        description="d",
        task="t",
        model="m",
        limits={"max_steps": 1},
        provider=FakeProvider(lambda r: tool_call("nothing")),
    )
    with pytest.raises(BudgetError, match="used all 1 steps"):
        agent.run("go")
