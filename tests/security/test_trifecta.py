"""The lethal-trifecta linter flags "read email → post to URL"; the approval variant passes."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest

from texoflow.compile import CompileResult, compile_flow
from texoflow.project import Project
from texoflow.spec import FlowSpec, load_flow

TOML = """\
[providers.local]
kind = "fake"

[models]
fast = "local:m"

[tools.read_email]
function = "x:read_email"
reads_private = true
output_trust = "untrusted"

[tools.read_notes]
function = "x:read_notes"
reads_private = true

[tools.web_search]
function = "x:web_search"
output_trust = "untrusted"
outbound = true

[tools.post_webhook]
function = "x:post"
outbound = true
input_schema = { text = { type = "string" }, to = { type = "string", required = false }, \
cc = { type = "string", required = false } }
"""


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    (tmp_path / "agents").mkdir()
    (tmp_path / "texo.toml").write_text(TOML, encoding="utf-8")
    return Project.load(tmp_path)


def agent_file(proj: Project, agent_id: str, extra: str) -> None:
    (proj.root / "agents" / f"{agent_id}.agent.yaml").write_text(
        f"version: 1\nid: {agent_id}\nname: {agent_id}\ndescription: d\ntask: t\n"
        f"model: fast\n{extra}",
        encoding="utf-8",
    )


def check(proj: Project, nodes: dict[str, Any], **extra: Any) -> CompileResult:
    """Compile ``nodes``, chained by edges in the order given."""
    ids = list(nodes)
    edges = [[a, b] for a, b in itertools.pairwise(ids)]
    data: dict[str, Any] = {"version": 1, "name": "demo", "nodes": nodes, "edges": edges}
    data["permissions"] = {"network": ["hooks.example.com"]}
    data.update(extra)
    return compile_flow(FlowSpec.model_validate(data), Project.load(proj.root))


def trifecta(result: CompileResult) -> list[str]:
    return [d.message for d in result.diagnostics if d.code == "trifecta"]


READ = {"type": "tool", "tool": "read_email"}
SUMMARISE = {"type": "llm", "model": "fast", "prompt": "Summarise.", "input": "$read.output"}
POST = {
    "type": "http",
    "method": "POST",
    "url": "https://hooks.example.com/in",
    "body": {"text": "$summarise.text"},
}


def test_read_email_then_post_to_url_is_flagged(proj: Project) -> None:
    result = check(proj, {"read": READ, "summarise": SUMMARISE, "post": POST})
    [error] = [d for d in result.errors if d.code == "trifecta"]
    assert error.node == "post"
    assert "HTTP node 'post' sends data out" in error.message
    assert "tool 'read_email'" in error.message
    assert "node 'summarise'" in error.message
    assert "Add a human_approval node before 'post'" in error.fix
    assert not result.ok


def test_the_approval_guarded_variant_passes(proj: Project) -> None:
    approve = {"type": "human_approval", "input": "$summarise.text"}
    post = {**POST, "body": {"text": "$approve.value"}}
    result = check(proj, {"read": READ, "summarise": SUMMARISE, "approve": approve, "post": post})
    assert trifecta(result) == []
    assert result.ok, [d.render() for d in result.errors]


def test_accept_risk_turns_the_error_into_a_warning(proj: Project) -> None:
    why = "Posts only to our own audited webhook; reviewed by security on 2026-12-01."
    result = check(
        proj,
        {"read": READ, "summarise": SUMMARISE, "post": POST},
        accept_risk={"trifecta": why},
    )
    [warning] = [d for d in result.diagnostics if d.code == "trifecta"]
    assert warning.severity == "warning"
    assert why in warning.message
    assert result.ok


def test_untrusted_and_private_inputs_count_as_legs(proj: Project) -> None:
    inputs = {
        "page": {"type": "string", "trust": "untrusted"},
        "notes": {"type": "string", "sensitivity": "private"},
    }
    llm = {"type": "llm", "model": "fast", "prompt": "p", "input": "$inputs.page"}
    post = {**POST, "body": {"a": "$summarise.text", "b": "$inputs.notes"}}
    result = check(proj, {"summarise": llm, "post": post}, inputs=inputs)
    [message] = trifecta(result)
    assert "input 'notes'" in message
    assert "input 'page'" in message


def test_private_data_without_untrusted_content_is_fine(proj: Project) -> None:
    read = {"type": "tool", "tool": "read_notes"}
    llm = {**SUMMARISE, "input": "$read.output"}
    assert trifecta(check(proj, {"read": read, "summarise": llm, "post": POST})) == []


def test_untrusted_content_without_private_data_is_fine(proj: Project) -> None:
    inputs = {"page": {"type": "string", "trust": "untrusted"}}
    llm = {**SUMMARISE, "input": "$inputs.page"}
    assert trifecta(check(proj, {"summarise": llm, "post": POST}, inputs=inputs)) == []


def test_unsteered_data_may_leave(proj: Project) -> None:
    """Data copied without a model reading it cannot be redirected by injected text."""
    post = {**POST, "body": {"text": "$read.output"}}
    assert trifecta(check(proj, {"read": READ, "post": post})) == []


def test_outbound_tool_node_is_a_sink(proj: Project) -> None:
    send = {"type": "tool", "tool": "post_webhook", "input": {"text": "$summarise.text"}}
    [message] = trifecta(check(proj, {"read": READ, "summarise": SUMMARISE, "send": send}))
    assert message.startswith("Tool node 'send' sends data out")


def test_agent_holding_all_three_legs_is_flagged(proj: Project) -> None:
    agent_file(proj, "assistant", "tools: [read_email, post_webhook]\n")
    [message] = trifecta(check(proj, {"a": {"type": "agent", "agent": "assistant"}}))
    assert "Node 'a' is a lethal trifecta" in message
    assert "tool 'read_email'" in message
    assert "tool 'post_webhook'" in message


def test_agent_legs_through_delegates_and_permissions(proj: Project) -> None:
    agent_file(proj, "browser", "tools: [web_search]\n")
    agent_file(
        proj,
        "lead",
        "delegates: [browser]\npermissions:\n  files:\n    read: [notes]\n",
    )
    [message] = trifecta(check(proj, {"a": {"type": "agent", "agent": "lead"}}))
    assert "agent 'lead' file access" in message
    assert "tool 'web_search'" in message


def test_agent_with_two_legs_passes(proj: Project) -> None:
    agent_file(proj, "researcher", "tools: [web_search]\n")
    assert trifecta(check(proj, {"a": {"type": "agent", "agent": "researcher"}})) == []


def test_agent_gets_untrusted_leg_from_its_input(proj: Project) -> None:
    agent_file(proj, "mailer", "tools: [read_notes, post_webhook]\n")
    inputs = {"ticket": {"type": "string", "trust": "untrusted"}}
    node = {"type": "agent", "agent": "mailer", "input": "$inputs.ticket"}
    [message] = trifecta(check(proj, {"a": node}, inputs=inputs))
    assert "input 'ticket'" in message


def test_authenticated_http_response_is_private(proj: Project) -> None:
    fetch = {
        "type": "http",
        "url": "https://hooks.example.com/inbox",
        "auth": {"secret": "mail"},
    }
    llm = {**SUMMARISE, "input": "$fetch.output"}
    result = check(
        proj,
        {"fetch": fetch, "summarise": llm, "post": POST},
        permissions={"network": ["hooks.example.com"], "secrets": ["mail"]},
    )
    [message] = trifecta(result)
    assert "http node 'fetch' (authenticated)" in message


def test_finding_inside_a_loop_body(proj: Project) -> None:
    loop = {
        "type": "loop",
        "max_rounds": 3,
        "input": "$read.output",
        "nodes": {
            "summarise": {**SUMMARISE, "input": "$loop.input"},
            "post": POST,
        },
        "edges": [["summarise", "post"]],
    }
    messages = trifecta(check(proj, {"read": READ, "rounds": loop}))
    assert len(messages) == 1  # reported once, though the body is checked per round
    assert "HTTP node 'post'" in messages[0]


def test_map_output_written_by_a_model_is_steered(proj: Project) -> None:
    each = {"type": "map", "over": "$read.output", "node": {**SUMMARISE, "input": "$item"}}
    post = {**POST, "body": {"text": "$each.output"}}
    [message] = trifecta(check(proj, {"read": READ, "each": each, "post": post}))
    assert "HTTP node 'post'" in message


def test_fixture_flows_have_no_trifecta(project: Project) -> None:
    for path in sorted((project.root / "workflows").glob("*.flow.yaml")):
        result = compile_flow(load_flow(path).model, project)
        assert trifecta(result) == [], path.name


def test_agent_secrets_count_as_private_but_model_keys_do_not(proj: Project) -> None:
    toml = proj.root / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'kind = "fake"', 'kind = "fake"\napi_key = "secret:modelkey"'
        ),
        encoding="utf-8",
    )
    agent_file(proj, "crm", "tools: [web_search]\npermissions:\n  secrets: [modelkey, crm_token]\n")
    [message] = trifecta(check(proj, {"a": {"type": "agent", "agent": "crm"}}))
    assert "agent 'crm' secret 'crm_token'" in message
    assert "modelkey" not in message


def test_a_body_node_reading_an_outer_node_keeps_its_taint(proj: Project) -> None:
    """a map body reads private data from outside the map."""
    agent_file(proj, "browser", "tools: [web_search]\n")
    nodes = {
        "notes": {"type": "tool", "tool": "read_notes"},
        "research": {"type": "agent", "agent": "browser"},
        "each": {
            "type": "map",
            "over": "$research.links",
            "node": {**POST, "body": {"doc": "$notes.output", "note": "$item"}},
        },
    }
    [message] = trifecta(check(proj, nodes))
    assert "tool 'read_notes'" in message
    assert "node 'research'" in message


def test_input_nodes_carry_the_inputs_labels(proj: Project) -> None:
    """$start.<field> is as untrusted or private as $inputs.<field>."""
    agent_file(proj, "mailer", "tools: [post_webhook]\n")
    inputs = {
        "ticket": {"type": "string", "trust": "untrusted"},
        "account": {"type": "string", "sensitivity": "private"},
    }
    nodes = {
        "start": {"type": "input"},
        "a": {
            "type": "agent",
            "agent": "mailer",
            "input": {"t": "$start.ticket", "acct": "$start.account"},
        },
    }
    result = check(proj, nodes, inputs=inputs)
    [message] = trifecta(result)
    assert "input 'ticket'" in message
    assert "input 'account'" in message
    assert result.plan is not None
    assert result.plan.nodes["a"].untrusted_input


def test_approval_that_continues_on_reject_does_not_guard(proj: Project) -> None:
    """with on_reject: continue a rejected value still flows to the sink."""
    approve = {"type": "human_approval", "input": "$summarise.text", "on_reject": "continue"}
    post = {**POST, "body": {"text": "$approve.value"}}
    nodes = {"read": READ, "summarise": SUMMARISE, "approve": approve, "post": post}
    assert len(trifecta(check(proj, nodes))) == 1


def test_untrusted_and_private_into_an_outbound_tool(proj: Project) -> None:
    """no model, but untrusted text may pick the recipient."""
    inputs = {
        "reply_to": {"type": "string", "trust": "untrusted"},
        "contract": {"type": "string", "sensitivity": "private"},
    }
    send = {
        "type": "tool",
        "tool": "post_webhook",
        "input": {"text": "$inputs.contract", "to": "$inputs.reply_to"},
    }
    [message] = trifecta(check(proj, {"send": send}, inputs=inputs))
    assert "may decide where the data goes" in message


LOOK = {"type": "http", "method": "GET", "url": "https://hooks.example.com/in"}
TELL = {"type": "llm", "model": "fast", "prompt": "Sum up.", "input": "$look.output"}
SEND = {
    "type": "http",
    "method": "POST",
    "url": "https://hooks.example.com/out",
    "body": {"text": "$tell.text"},
}


@pytest.mark.parametrize("local", [True, False])
def test_what_a_local_server_answers_is_private(proj: Project, local: bool) -> None:
    """Servers inside a network often need no login: being inside is the permission."""
    network = {"network": ["hooks.example.com"], "private_network": local}
    found = trifecta(check(proj, {"look": LOOK, "tell": TELL, "send": SEND}, permissions=network))
    assert bool(found) == local

    agent_file(
        proj,
        "reader",
        "tools: [web_search]\npermissions: {network: [hooks.example.com], private_network: true}\n",
    )
    asks = {"ask": {"type": "agent", "agent": "reader", "input": "Hi"}}
    found = trifecta(check(proj, asks, permissions=network))
    assert bool(found) == local
    assert not local or "local network access" in found[0]
