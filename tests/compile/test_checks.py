"""Compile checks: one test per problem, each asserting its plain-language message and fix."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from texoflow.compile import CompileResult, compile_document, compile_flow
from texoflow.errors import CompileError, Diagnostic
from texoflow.project import Project
from texoflow.spec import FlowSpec, load_flow

SECRETS = {"secrets": ["openai"]}


def flow(nodes: dict[str, Any], edges: list[list[str]] | None = None, **extra: Any) -> FlowSpec:
    data: dict[str, Any] = {"version": 1, "name": "demo", "nodes": nodes, "edges": edges or []}
    data.setdefault("permissions", SECRETS)
    data.update(extra)
    return FlowSpec.model_validate(data)


def check(project: Project, spec: FlowSpec) -> CompileResult:
    return compile_flow(spec, project)


def only(result: CompileResult, code: str) -> Diagnostic:
    found = [d for d in result.diagnostics if d.code == code]
    # Other warnings (e.g. a node left unconnected by a broken edge) are allowed.
    others = [d.render() for d in result.errors if d.code != code]
    assert len(found) == 1, f"expected one '{code}', got {len(found)}; others: {others}"
    assert not others, others
    return found[0]


def llm(**extra: Any) -> dict[str, Any]:
    return {"type": "llm", "model": "fast", "prompt": "Say hi.", **extra}


# ----------------------------------------------------------------- graph


def test_valid_fixture_flows_compile_cleanly(project: Project) -> None:
    for path in sorted((project.root / "workflows").glob("*.flow.yaml")):
        result = compile_document(load_flow(path), project)
        assert result.ok, [d.render() for d in result.diagnostics]
        assert result.warnings == []


def test_unknown_node_in_edge(project: Project) -> None:
    d = only(check(project, flow({"a": llm()}, [["a", "b"]])), "unknown_node")
    assert d.message == "Edge [a, b] uses unknown node 'b'."
    assert d.fix == "Add the node or fix the edge."


def test_unknown_node_in_edge_suggests(project: Project) -> None:
    d = only(
        check(project, flow({"draft": llm(), "review": llm()}, [["draft", "reveiw"]])),
        "unknown_node",
    )
    assert d.fix.endswith("Did you mean 'review'?")


def test_cycle(project: Project) -> None:
    spec = flow({"a": llm(), "b": llm(), "c": llm()}, [["a", "b"], ["b", "c"], ["c", "b"]])
    result = check(project, spec)
    d = only(result, "cycle")
    assert d.message == "These steps would run in a circle: b → c → b."
    assert "loop step with max_rounds" in d.fix
    assert result.plan is None
    with pytest.raises(CompileError, match="in a circle"):
        result.raise_for_errors()


def test_self_edge_is_a_cycle(project: Project) -> None:
    d = only(check(project, flow({"a": llm()}, [["a", "a"]])), "cycle")
    assert d.message == "These steps would run in a circle: a → a."


def test_isolated_node_is_a_warning(project: Project) -> None:
    result = check(project, flow({"a": llm(), "b": llm(), "c": llm()}, [["a", "b"]]))
    d = only(result, "isolated")
    assert d.severity == "warning"
    assert d.node == "c"
    assert result.ok


# ------------------------------------------------------------ references


def test_unknown_input(project: Project) -> None:
    spec = flow({"a": llm(input={"t": "$inputs.tikcet"})}, inputs={"ticket": {"type": "string"}})
    d = only(check(project, spec), "unknown_input")
    assert d.message == "node 'a' input uses $inputs.tikcet, but the flow has no input 'tikcet'."
    assert d.fix.endswith("Did you mean 'ticket'?")


def test_reference_to_node_that_runs_later(project: Project) -> None:
    spec = flow({"a": llm(input={"x": "$b.text"}), "b": llm()}, [["a", "b"]])
    d = only(check(project, spec), "not_before")
    assert d.message == "node 'a' input uses $b.text, but 'b' does not run before 'a'."
    assert d.fix == "Add the edge [b, a] (or a path of edges)."


def test_reference_without_edge(project: Project) -> None:
    result = check(project, flow({"a": llm(), "b": llm(input={"x": "$a.text"})}))
    assert [d.code for d in result.errors] == ["not_before"]


def test_reference_to_unknown_node(project: Project) -> None:
    d = only(check(project, flow({"a": llm(input={"x": "$nobody.text"})})), "unknown_ref")
    assert d.message == "node 'a' input uses $nobody.text, but there is no node 'nobody'."


def test_unknown_output_field_lists_fields(project: Project) -> None:
    classify = llm(
        output_schema={"category": {"enum": ["billing", "bug"]}, "urgent": {"type": "boolean"}}
    )
    spec = flow(
        {"classify": classify, "b": llm(input={"x": "$classify.catgory"})}, [["classify", "b"]]
    )
    d = only(check(project, spec), "unknown_field")
    assert d.message == (
        "node 'b' input uses $classify.catgory, but there is no field 'catgory'. "
        "Its fields: category, urgent."
    )
    assert d.fix.endswith("Did you mean 'category'?")


def test_nested_unknown_field(project: Project) -> None:
    spec = flow(
        {"r": {"type": "agent", "agent": "researcher"}, "b": llm(input={"x": "$r.sources.0.url"})},
        [["r", "b"]],
    )
    d = only(check(project, spec), "unknown_field")
    assert "no field 'url'" in d.message


def test_item_outside_map(project: Project) -> None:
    d = only(check(project, flow({"a": llm(input={"x": "$item"})})), "item_outside_map")
    assert d.fix == "$item is only available inside a map node's step."


def test_loop_reference_outside_loop(project: Project) -> None:
    d = only(check(project, flow({"a": llm(input={"x": "$loop.round"})})), "loop_outside_loop")
    assert "only available inside a loop node" in d.fix


def test_unknown_loop_reference(project: Project) -> None:
    loop = {"type": "loop", "max_rounds": 2, "nodes": {"w": llm(input={"x": "$loop.last.nobody"})}}
    d = only(check(project, flow({"l": loop})), "unknown_ref")
    assert "$loop.last.<node in this loop>" in d.fix


def test_loop_body_cannot_use_outer_node_that_runs_later(project: Project) -> None:
    loop = {"type": "loop", "max_rounds": 2, "nodes": {"w": llm(input={"x": "$after.text"})}}
    d = only(check(project, flow({"l": loop, "after": llm()}, [["l", "after"]])), "not_before")
    assert "does not run before this step" in d.message


def test_a_step_beside_a_loop_hides_an_outer_one_with_its_name(project: Project) -> None:
    """Which 'data' the inner loop read would depend on whether the one beside it had finished."""
    inner = {"type": "loop", "max_rounds": 1, "nodes": {"w": llm(input={"x": "$data.text"})}}
    outer = {"type": "loop", "max_rounds": 1, "nodes": {"data": llm(), "inner": inner}}
    spec = flow({"data": llm(), "outer": outer}, [["data", "outer"]])
    only(check(project, spec), "not_before")
    each = {"type": "map", "over": "$inputs.rows", "node": llm(input={"x": "$data.text"})}
    outer["nodes"] = {"data": llm(), "inner": each}
    spec = flow(
        {"data": llm(), "outer": outer}, [["data", "outer"]], inputs={"rows": {"type": "array"}}
    )
    only(check(project, spec), "not_before")
    outer["edges"] = [["data", "inner"]]  # now it is clear: the one in this loop
    spec = flow(
        {"data": llm(), "outer": outer}, [["data", "outer"]], inputs={"rows": {"type": "array"}}
    )
    assert check(project, spec).ok
    # A loop may share the name of an outer step that its body reads: it cannot have finished.
    outer["nodes"] = {"data": {**inner}}
    outer["edges"] = []
    assert check(project, flow({"data": llm(), "outer": outer}, [["data", "outer"]])).ok


def test_loop_body_can_use_outer_nodes_that_ran_before(project: Project) -> None:
    loop = {
        "type": "loop",
        "max_rounds": 2,
        "until": "$w.text == 'ok'",
        "nodes": {
            "w": llm(input={"x": "$before.text", "r": "$loop.round", "i": "$loop.input.seed"})
        },
        "input": {"seed": "$before.text"},
    }
    result = check(project, flow({"before": llm(), "l": loop}, [["before", "l"]]))
    assert result.ok, [d.render() for d in result.diagnostics]


# ----------------------------------------------------------- expressions


def test_bad_expression(project: Project) -> None:
    branch = {"type": "branch", "cases": [{"when": "len($a.text) > 0", "goto": "b"}]}
    spec = flow({"a": llm(), "br": branch, "b": llm()}, [["a", "br"], ["br", "b"]])
    d = only(check(project, spec), "bad_expression")
    assert d.message.startswith("node 'br' case 1: Expressions cannot use function calls")


def test_expression_reference_is_checked(project: Project) -> None:
    branch = {"type": "branch", "cases": [{"when": "$a.nope == 'x'", "goto": "b"}]}
    spec = flow({"a": llm(), "br": branch, "b": llm()}, [["a", "br"], ["br", "b"]])
    assert only(check(project, spec), "unknown_field").node == "br"


def test_enum_value_that_can_never_match(project: Project) -> None:
    classify = llm(output_schema={"category": {"enum": ["billing", "bug", "other"]}})
    branch = {
        "type": "branch",
        "cases": [
            {"when": "$classify.category == 'refund'", "goto": "b"},
            {"when": "$classify.category in ['bug', 'bill']", "goto": "b"},
        ],
    }
    spec = flow({"classify": classify, "br": branch, "b": llm()}, [["classify", "br"], ["br", "b"]])
    found = [d for d in check(project, spec).errors if d.code == "enum_value"]
    assert [d.message for d in found] == [
        "node 'br' case 1 compares with 'refund', which is not one of: billing, bug, other.",
        "node 'br' case 2 compares with 'bill', which is not one of: billing, bug, other.",
    ]
    assert found[1].fix.endswith("Did you mean 'billing'?")


def test_enum_literal_on_the_left(project: Project) -> None:
    classify = llm(output_schema={"category": {"enum": ["billing", "bug"]}})
    branch = {"type": "branch", "cases": [{"when": "'x' == $classify.category", "goto": "b"}]}
    spec = flow({"classify": classify, "br": branch, "b": llm()}, [["classify", "br"], ["br", "b"]])
    only(check(project, spec), "enum_value")


@pytest.mark.parametrize(
    "when",
    [
        "'bill' in $classify.category",
        "'x' not in $classify.category",
        "$classify.category in 'billing or bug'",
    ],
)
def test_a_part_of_an_enum_value_may_be_looked_for(project: Project, when: str) -> None:
    classify = llm(output_schema={"category": {"enum": ["billing", "bug"]}})
    branch = {"type": "branch", "cases": [{"when": when, "goto": "b"}]}
    spec = flow({"classify": classify, "br": branch, "b": llm()}, [["classify", "br"], ["br", "b"]])
    assert check(project, spec).errors == []


def test_until_can_use_the_item_of_a_map_around_the_loop(project: Project) -> None:
    again = {
        "type": "loop",
        "max_rounds": 3,
        "until": "$t.n >= $item",
        "nodes": {"t": {"type": "transform", "set": {"n": "$loop.round"}}},
    }
    spec = flow(
        {"m": {"type": "map", "over": "$inputs.xs", "node": again}},
        inputs={"xs": {"type": "array", "items": {"type": "integer"}}},
    )
    assert check(project, spec).errors == []
    alone = flow({"l": again})
    assert "item_outside_map" in {d.code for d in check(project, alone).errors}


def test_fields_of_an_object_that_declares_none_are_left_to_the_run(project: Project) -> None:
    inputs = {"o": {"type": "object"}, "closed": {"type": "object", "properties": {}}}
    ask = {"type": "http", "url": "https://api.example.com/x"}
    given = {"a": "$inputs.o.name.first", "b": "$ask.headers.etag"}
    nodes = {"ask": ask, "t": {"type": "transform", "set": given}}
    allowed = {"network": ["api.example.com"]}
    spec = flow(nodes, [["ask", "t"]], inputs=inputs, permissions=allowed)
    assert check(project, spec).errors == []
    given["c"] = "$inputs.closed.name"
    spec = flow(nodes, [["ask", "t"]], inputs=inputs, permissions=allowed)
    only(check(project, spec), "unknown_field")


# ---------------------------------------------------------------- models


def test_unknown_model(project: Project) -> None:
    d = only(check(project, flow({"a": llm(model="fsat")})), "unknown_model")
    assert d.message == "Model 'fsat' is not defined."
    assert 'fsat = "ollama:llama3.2"' in d.fix
    assert d.fix.endswith("Did you mean 'fast'?")


def test_alias_to_unknown_provider(tmp_path: Path) -> None:
    (tmp_path / "texo.toml").write_text('[models]\nfast = "nowhere:m"\n', encoding="utf-8")
    proj = Project.load(tmp_path)
    d = only(check(proj, flow({"a": llm()}, permissions={})), "unknown_provider")
    assert d.message == "Model 'fast' points to provider 'nowhere', which is not configured."
    assert d.fix == "Add [providers.nowhere] to texo.toml."


@pytest.mark.parametrize(
    ("target", "extra", "warned"),
    [
        ("older:gpt-6.2-sol", {"delegates": ["researcher"]}, True),
        ("older:gpt-6.2-sol-2026-11-01", {"tools": ["web_search"]}, True),
        ("older:gpt-6.2-sol", {}, False),
        ("older:gpt-6-luna", {"tools": ["web_search"]}, False),
        ("openai:gpt-6.2-sol", {"tools": ["web_search"]}, False),
        ("gateway:gpt-6.2-sol", {"tools": ["web_search"]}, False),
    ],
)
def test_an_openai_model_that_takes_no_tools_is_pointed_out(
    project_copy: Path, target: str, extra: dict[str, Any], warned: bool
) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8")
        + '\n[providers.gateway]\nkind = "openai_compat"\nbase_url = "https://gateway.test/v1"\n'
        + '\n[providers.older]\nkind = "openai_compat"\napi = "chat_completions"\n'
        + 'api_key = "secret:openai"\n',
        encoding="utf-8",
    )
    agent = {"name": "A", "description": "d", "task": "t", "model": target, **extra}
    node = {"type": "agent", "agent": agent, "input": {"q": "x"}}
    result = check(Project.load(project_copy), flow({"a": node}))
    found = [d for d in result.diagnostics if d.code == "model_without_tools"]
    assert len(found) == int(warned)
    if warned:
        assert found[0].severity == "warning"
        assert "inline agent has tools or delegates" in found[0].message
        assert 'Remove api = "chat_completions" from [providers.older]' in found[0].fix
        assert "gpt-6-luna" in found[0].fix


@pytest.mark.parametrize(
    ("target", "said"),
    [
        ("openai:gpt-4o-mini", ["2027-01-14", "gpt-6-luna"]),
        ("openai:gpt-6-luna", []),
        ("gateway:gpt-4o-mini", []),  # a gateway may keep it longer
    ],
)
def test_a_model_that_its_vendor_shuts_down_is_pointed_out_once(
    project_copy: Path, target: str, said: list[str]
) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8")
        + '\n[providers.gateway]\nkind = "openai_compat"\nbase_url = "https://gateway.test/v1"\n',
        encoding="utf-8",
    )
    both = flow({"a": llm(model=target), "b": llm(model=target)}, [["a", "b"]])
    result = check(Project.load(project_copy), both)
    found = [d for d in result.diagnostics if d.code == "model_ending"]
    assert result.ok, [d.render() for d in result.errors]
    assert len(found) == bool(said)
    for d in found:
        assert d.severity == "warning"
        assert said[0] in d.message
        assert said[1] in d.fix


@pytest.mark.parametrize(
    ("described", "warned"),
    [
        ("", True),
        ('input_schema = { q = { type = "string" } }', False),
        ("input_schema = {}", False),
    ],
)
def test_a_tool_whose_arguments_the_model_must_guess_is_pointed_out(
    project_copy: Path, described: str, warned: bool
) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8")
        + f'\n[tools.stock]\nfunction = "shop:stock"\n{described}\n',
        encoding="utf-8",
    )
    agent = {"name": "A", "description": "d", "task": "t", "model": "fast", "tools": ["stock"]}
    step = {"type": "agent", "agent": agent, "input": {"q": "x"}}
    both = flow({"a": step, "b": step}, [["a", "b"]])  # said once, not at every step
    result = check(Project.load(project_copy), both)
    found = [d for d in result.diagnostics if d.code == "tool_without_input"]
    assert result.ok, [d.render() for d in result.errors]
    assert len(found) == int(warned)
    if warned:
        assert found[0].severity == "warning"
        assert "uses tool 'stock'" in found[0].message
        assert "[tools.stock]" in found[0].fix


def test_fallback_model_is_checked(project: Project) -> None:
    only(check(project, flow({"a": llm(fallback_model="missing")})), "unknown_model")


def test_secret_used_by_model_must_be_declared(project: Project) -> None:
    d = only(check(project, flow({"a": llm()}, permissions={})), "undeclared_secret")
    assert d.message == (
        "Secret 'openai' is used by model 'fast' (provider 'openai') but not declared."
    )
    assert d.fix == "Add 'openai' to permissions.secrets in this flow."


def test_local_model_needs_no_secret(project: Project) -> None:
    assert check(project, flow({"a": llm(model="local")}, permissions={})).ok


def test_http_auth_secret_must_be_declared(project: Project) -> None:
    http = {"type": "http", "url": "https://api.example.com", "auth": {"secret": "github"}}
    d = only(check(project, flow({"h": http})), "undeclared_secret")
    assert "used by HTTP node 'h'" in d.message


# ----------------------------------------------------------------- files


def test_prompt_file_missing(project: Project) -> None:
    d = only(check(project, flow({"a": llm(prompt="prompts/missing.md")})), "file_missing")
    assert d.message == "prompt file 'prompts/missing.md' does not exist."


def test_prompt_file_outside_project(project: Project) -> None:
    d = only(check(project, flow({"a": llm(prompt="../../secrets.md")})), "path_outside")
    assert "outside the project folder" in d.message


def test_inline_prompt_mentioning_md_is_not_a_file(project: Project) -> None:
    assert check(project, flow({"a": llm(prompt="Summarise the notes.\nFormat as README.md")})).ok


# ---------------------------------------------------------------- agents


def test_unknown_agent(project: Project) -> None:
    d = only(check(project, flow({"a": {"type": "agent", "agent": "writter"}})), "unknown_agent")
    assert d.message == "There is no agent 'writter' in agents/."
    assert d.fix.endswith("Did you mean 'writer'?")


def test_node_cannot_give_agent_more_tools(project: Project) -> None:
    node = {"type": "agent", "agent": "researcher", "tools": ["web_search", "send_email"]}
    d = only(check(project, flow({"r": node})), "tool_not_allowed")
    assert d.message == (
        "Node 'r' gives agent 'researcher' tool 'send_email', which the agent does not allow."
    )


def test_node_cannot_loosen_agent_limits(project: Project) -> None:
    node = {"type": "agent", "agent": "researcher", "limits": {"max_steps": 20}}
    d = only(check(project, flow({"r": node})), "looser_limit")
    assert d.message == "Node 'r' sets limits.max_steps to 20, looser than the agent's 8."


def test_overrides_are_applied_to_the_plan(project: Project) -> None:
    node = {
        "type": "agent",
        "agent": "researcher",
        "tools": ["web_search"],
        "limits": {"max_steps": 3},
        "task": "Find one source.",
    }
    plan = check(project, flow({"r": node})).raise_for_errors()
    agent = plan.nodes["r"].agent
    assert agent is not None
    assert (agent.tools, agent.limits.max_steps, agent.task) == (
        ["web_search"],
        3,
        "Find one source.",
    )
    assert agent.limits.max_cost_usd == 0.10
    assert project.agents()["researcher"].model.tools == ["web_search", "read_url"]


def test_inline_agent_with_unknown_tool(project: Project) -> None:
    inline = {"name": "Q", "description": "d", "task": "t", "model": "fast", "tools": ["web_serch"]}
    d = only(check(project, flow({"a": {"type": "agent", "agent": inline}})), "unknown_tool")
    assert d.message == "inline agent lists tool 'web_serch', which is not registered."
    assert d.fix.endswith("Did you mean 'web_search'?")


def _agent_project(root: Path, agents: dict[str, str]) -> Project:
    (root / "agents").mkdir(parents=True)
    (root / "texo.toml").write_text(
        '[providers.local]\nkind = "fake"\n[models]\nfast = "local:m"\n[tools.web_search]\n'
        'function = "x:y"\n[tools.read_url]\nfunction = "x:z"\n'
        '[tools.ping]\nfunction = "x:p"\ninput_schema = { host = { type = "string" } }\n',
        encoding="utf-8",
    )
    for agent_id, extra in agents.items():
        (root / "agents" / f"{agent_id}.agent.yaml").write_text(
            f"version: 1\nid: {agent_id}\nname: {agent_id}\ndescription: d\ntask: t\n"
            f"model: fast\n{extra}",
            encoding="utf-8",
        )
    return Project.load(root)


def test_delegate_cycle(tmp_path: Path) -> None:
    proj = _agent_project(
        tmp_path, {"lead": "delegates: [helper]\n", "helper": "delegates: [lead]\n"}
    )
    result = check(proj, flow({"a": {"type": "agent", "agent": "lead"}}, permissions={}))
    messages = sorted(d.message for d in result.errors)
    assert "Agents delegate in a circle: lead → helper → lead." in messages


def test_unknown_delegate(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {"lead": "delegates: [ghost]\n"})
    d = only(
        check(proj, flow({"a": {"type": "agent", "agent": "lead"}}, permissions={})),
        "unknown_agent",
    )
    assert d.message == "agent 'lead' delegates to unknown agent 'ghost'."


def test_agent_input_schema(tmp_path: Path) -> None:
    schema = "input_schema:\n  question: {type: string}\n  depth: {type: integer}\n"
    proj = _agent_project(tmp_path, {"asker": schema})
    spec = flow(
        {"a": {"type": "agent", "agent": "asker", "input": {"depth": "deep"}}}, permissions={}
    )
    codes = sorted(d.code for d in check(proj, spec).errors)
    assert codes == ["missing_input", "type_mismatch"]


def test_tool_input_schema(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {})
    spec = flow({"t": {"type": "tool", "tool": "ping", "input": {"host": 5}}}, permissions={})
    d = only(check(proj, spec), "type_mismatch")
    assert d.message == "Node 't' passes integer as 'host', but tool 'ping' expects string."


def test_a_field_that_a_tool_does_not_take(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {})
    step = {"type": "tool", "tool": "ping", "input": {"host": "a", "hots": "b"}}
    d = only(check(proj, flow({"t": step}, permissions={})), "unknown_input")
    assert d.message == "Node 't' passes 'hots', which tool 'ping' does not take."
    assert "Did you mean 'host'?" in d.fix
    free = {"type": "tool", "tool": "read_url", "input": {"anything": 1}}  # it declares nothing
    assert check(proj, flow({"t": free}, permissions={})).ok


def test_a_tool_step_without_input_lacks_what_the_tool_needs(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {})
    d = only(
        check(proj, flow({"t": {"type": "tool", "tool": "ping"}}, permissions={})), "missing_input"
    )
    assert d.message == "Node 't' does not pass 'host', which tool 'ping' requires."


def test_a_default_that_a_step_would_use_must_fit(tmp_path: Path) -> None:
    schema = "input_schema:\n  depth: {type: integer, default: deep}\n"
    proj = _agent_project(tmp_path, {"asker": schema})
    step = {"type": "agent", "agent": "asker", "input": {}}
    d = only(check(proj, flow({"a": step}, permissions={})), "bad_default")
    assert "the default agent 'asker' has for it does not match its type integer" in d.message
    step["input"] = {"depth": 3}
    assert check(proj, flow({"a": step}, permissions={})).errors == []


def test_broken_agent_file_is_reported(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {})
    (tmp_path / "agents" / "bad.agent.yaml").write_text("version: 1\n", encoding="utf-8")
    result = check(proj, flow({"a": llm()}, permissions={}))
    assert any(d.file and d.file.name == "bad.agent.yaml" for d in result.errors)


def test_a_broken_agent_file_is_the_only_mistake_named(tmp_path: Path) -> None:
    """Not that the other agents, or the broken one, did not exist."""
    proj = _agent_project(tmp_path, {"good": "delegates: [bad]\n"})
    (tmp_path / "agents" / "bad.agent.yaml").write_text("version: 1\nid: bad\n", encoding="utf-8")
    steps = {"a": {"type": "agent", "agent": "good"}, "b": {"type": "agent", "agent": "bad"}}
    result = check(proj, flow(steps, permissions={}))
    assert {d.file.name for d in result.errors if d.file} == {"bad.agent.yaml"}
    steps["c"] = {"type": "agent", "agent": "godo"}
    message = "There is no agent 'godo' in agents/."
    [unknown] = [d for d in check(proj, flow(steps, permissions={})).errors if d.node == "c"]
    assert unknown.message == message
    assert "Did you mean 'good'?" in unknown.fix


# ---------------------------------------------------------------- router


def test_router_rule_and_default_must_be_candidates(project: Project) -> None:
    router = {
        "type": "router",
        "agents": ["billing_agent", "tech_agent"],
        "rules": [{"when": "true", "agent": "writer"}],
        "default": "critic",
    }
    codes = sorted(d.code for d in check(project, flow({"r": router})).errors)
    assert codes == ["router_default", "router_rule_agent"]


def test_router_needs_a_model_unless_rules_decide(tmp_path: Path) -> None:
    proj = _agent_project(tmp_path, {"a1": "", "a2": ""})
    (tmp_path / "texo.toml").write_text('[providers.local]\nkind = "fake"\n', encoding="utf-8")
    proj = Project.load(tmp_path)
    router = {"type": "router", "agents": ["a1", "a2"]}
    result = check(proj, flow({"r": router}, permissions={}))
    assert "Model 'fast' is not defined." in [d.message for d in result.errors]
    ruled = {**router, "rules": [{"when": "true", "agent": "a1"}], "default": "a2"}
    result = check(proj, flow({"r": ruled}, permissions={}))
    assert [d.code for d in result.errors if d.code == "unknown_model"] == ["unknown_model"] * 2


def test_router_output_is_the_fields_every_agent_returns(project: Project) -> None:
    router = {"type": "router", "agents": ["billing_agent", "tech_agent"]}
    plan = check(project, flow({"r": router})).raise_for_errors()
    output = plan.nodes["r"].output_type
    assert output is not None
    assert list(output.properties or {}) == ["reply"]
    assert set(plan.nodes["r"].agents) == {"billing_agent", "tech_agent"}


# ---------------------------------------------------------- other nodes


def test_http_url_must_be_absolute(project: Project) -> None:
    d = only(check(project, flow({"h": {"type": "http", "url": "api.example.com/x"}})), "bad_url")
    assert d.fix == "Write the full address, e.g. https://api.example.com/items."


@pytest.mark.parametrize(
    ("url", "hosts", "code"),
    [
        ("https://api.example.com/x", [], "host_not_allowed"),
        ("https://api.example.com/x", ["example.com"], "host_not_allowed"),
        ("https://user:pw@api.example.com/x", ["api.example.com"], "bad_url"),
        ("https://", [], "bad_url"),
        ("https://api.example.com:99999/x", ["api.example.com"], "bad_url"),
        ("https://api.example.com/x", ["api.example.com"], None),
        ("https://API.example.com./x", ["*.example.com"], None),
    ],
)
def test_an_address_that_will_be_refused(
    project: Project, url: str, hosts: list[str], code: str | None
) -> None:
    """A warning: the run itself refuses it, whatever this check says."""
    step = {"h": {"type": "http", "url": url}}
    result = check(project, flow(step, permissions={"network": hosts}))
    assert result.ok
    assert [d.code for d in result.warnings] == ([code] if code else [])


def test_plain_http_is_a_warning(project: Project) -> None:
    result = check(project, flow({"h": {"type": "http", "url": "http://api.example.com"}}))
    assert only(result, "insecure_url").severity == "warning"


@pytest.mark.parametrize(("limit", "said"), [(10_000_000, False), (10_000_001, True)])
def test_an_answer_that_no_result_can_hold(project: Project, limit: int, said: bool) -> None:
    step = {"type": "http", "url": "https://api.example.com", "max_bytes": limit}
    result = check(project, flow({"h": step}, permissions={"network": ["api.example.com"]}))
    assert result.ok
    assert [d.code for d in result.warnings] == ["max_bytes"] * said


def test_branch_target_needs_an_edge(project: Project) -> None:
    branch = {"type": "branch", "cases": [{"when": "true", "goto": "b"}], "default": "c"}
    spec = flow({"br": branch, "b": llm(), "c": llm()}, [["br", "c"]])
    d = only(check(project, spec), "branch_edge")
    assert d.message == "Branch 'br' goes to 'b', but there is no edge [br, b]."


def test_branch_edge_needs_a_case(project: Project) -> None:
    branch = {"type": "branch", "cases": [{"when": "true", "goto": "b"}]}
    spec = flow({"br": branch, "b": llm(), "c": llm()}, [["br", "b"], ["br", "c"]])
    d = only(check(project, spec), "branch_edge")
    assert d.fix == "Add a case with goto: c, or set default: c."


def test_branch_to_unknown_node(project: Project) -> None:
    branch = {"type": "branch", "cases": [{"when": "true", "goto": "nowhere"}]}
    assert only(check(project, flow({"br": branch})), "unknown_node").node == "br"


def test_map_over_must_be_a_reference(project: Project) -> None:
    node = {"type": "map", "over": "not a ref", "node": llm()}
    assert only(check(project, flow({"m": node})), "map_over").node == "m"


def test_map_over_must_be_a_list(project: Project) -> None:
    node = {"type": "map", "over": "$a.text", "node": llm(input={"x": "$item"})}
    d = only(check(project, flow({"a": llm(), "m": node}, [["a", "m"]])), "map_not_list")
    assert d.message == "Map node 'm' runs over $a.text, which is string, not a list."


def test_map_item_type_flows_into_the_step(project: Project) -> None:
    node = {
        "type": "map",
        "over": "$r.sources",
        "node": {"type": "transform", "set": {"s": "$item.oops"}},
    }
    spec = flow({"r": {"type": "agent", "agent": "researcher"}, "m": node}, [["r", "m"]])
    d = only(check(project, spec), "unknown_field")
    assert "$item.oops" in d.message


def test_merge_without_inputs(project: Project) -> None:
    d = only(check(project, flow({"m": {"type": "merge"}})), "merge_without_inputs")
    assert d.fix == "Connect the branches it should combine."


def test_bad_template(project: Project) -> None:
    node = {"type": "transform", "template": "Hello {{ name"}
    d = only(check(project, flow({"t": node})), "bad_template")
    assert d.message.startswith("The template of 't' is not a valid template")


# --------------------------------------------------------------- outputs


def test_output_without_source(project: Project) -> None:
    d = only(
        check(project, flow({"a": llm()}, outputs={"reply": {"type": "string"}})),
        "output_without_source",
    )
    assert d.message == "Output 'reply' is never set."


def test_output_type_mismatch(project: Project) -> None:
    spec = flow({"a": llm()}, outputs={"reply": {"type": "boolean", "from": "$a.text"}})
    d = only(check(project, spec), "type_mismatch")
    assert d.message == "Output 'reply' is declared boolean but $a.text is string."


def test_output_from_unknown_field(project: Project) -> None:
    spec = flow({"a": llm()}, outputs={"reply": {"type": "string", "from": "$a.txt"}})
    assert only(check(project, spec), "unknown_field").message.startswith("output 'reply' uses")


def test_output_node_sets_undeclared_output(project: Project) -> None:
    out = {"type": "output", "values": {"extra": "$a.text"}}
    d = only(check(project, flow({"a": llm(), "o": out}, [["a", "o"]])), "undeclared_output")
    assert d.fix == "Declare 'extra' under outputs:, with its type."


def test_output_set_twice(project: Project) -> None:
    out1 = {"type": "output", "values": {"reply": "$a.text"}}
    out2 = {"type": "output", "values": {"reply": "$a.text"}}
    spec = flow(
        {"a": llm(), "o1": out1, "o2": out2},
        [["a", "o1"], ["a", "o2"]],
        outputs={"reply": {"type": "string"}},
    )
    assert only(check(project, spec), "output_twice").message == (
        "Output 'reply' is set by both 'o1' and 'o2'."
    )


def test_output_from_and_output_node(project: Project) -> None:
    out = {"type": "output", "values": {"reply": "$a.text"}}
    spec = flow(
        {"a": llm(), "o": out},
        [["a", "o"]],
        outputs={"reply": {"type": "string", "from": "$a.text"}},
    )
    d = only(check(project, spec), "output_twice")
    assert d.message == "Output 'reply' has 'from' and is also set by 'o'."


def test_input_default_must_match_type(project: Project) -> None:
    spec = flow({"a": llm()}, inputs={"n": {"type": "integer", "default": "three"}})
    d = only(check(project, spec), "bad_default")
    assert d.message == "Input 'n' default does not match its type integer."


@pytest.mark.parametrize("default", [float("nan"), float("inf"), [1, float("-inf")]])
def test_input_default_must_be_a_number_that_can_be_saved(project: Project, default: Any) -> None:
    kind = "array" if isinstance(default, list) else "number"
    spec = flow({"a": llm()}, inputs={"n": {"type": kind, "default": default}})
    d = only(check(project, spec), "bad_default")
    assert d.message.startswith("Input 'n' default is not plain JSON data")


# --------------------------------------------------- locations in files


def test_diagnostics_carry_file_and_line(project_copy: Path) -> None:
    path = project_copy / "workflows" / "support_triage.flow.yaml"
    text = path.read_text(encoding="utf-8").replace("model: fast ", "model: fsat ")
    path.write_text(text, encoding="utf-8")
    proj = Project.load(project_copy)
    d = only(compile_document(load_flow(path), proj), "unknown_model")
    assert d.file == path
    assert d.line == 11
    assert d.render().startswith(f"{path.as_posix()}:11: error: node 'classify': Model 'fsat'")


def test_problems_in_nested_steps_name_the_whole_path(project: Project) -> None:
    def fill(ref: str) -> dict[str, Any]:
        return {"type": "transform", "template": "x", "input": ref}

    each = {"type": "map", "over": "$loop.input", "node": fill("$gone")}
    review = {
        "type": "loop",
        "max_rounds": 2,
        "until": "$nope.done",
        "nodes": {"draft": fill("$missing"), "each": each},
    }
    found = check(project, flow({"review": review})).diagnostics
    assert [d.node for d in found if d.severity == "error"] == [
        "review.draft",
        "review.each.node",
        "review",
    ]
