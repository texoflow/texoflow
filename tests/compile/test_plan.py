"""The run plan the runtime will execute: order, wiring, resolved agents, types and outputs."""

from __future__ import annotations

from texoflow.compile import Plan, compile_document
from texoflow.project import ModelRef, Project
from texoflow.spec import load_flow


def plan_for(project: Project, name: str) -> Plan:
    doc = load_flow(project.root / "workflows" / f"{name}.flow.yaml")
    return compile_document(doc, project).raise_for_errors()


def test_support_triage_plan(project: Project) -> None:
    plan = plan_for(project, "support_triage")
    assert plan.order == ("classify", "route", "approve")
    assert plan.roots == ("classify",)
    assert plan.nodes["route"].preds == ("classify",)
    assert plan.nodes["classify"].succs == ("route",)
    assert plan.nodes["classify"].model == ModelRef("openai", "gpt-4.1-mini", alias="fast")
    assert plan.nodes["route"].model == ModelRef("openai", "gpt-4.1-mini", alias="fast")
    assert plan.outputs == {"reply": "$approve.value"}
    assert plan.secrets == frozenset({"openai"})
    approve = plan.nodes["approve"].output_type
    assert approve is not None
    assert approve.lookup(("value",)).kind == "string"  # type: ignore[union-attr]  # $route.reply
    assert approve.lookup(("approved",)).kind == "boolean"  # type: ignore[union-attr]


def test_parallel_branches_share_a_level(project: Project) -> None:
    plan = plan_for(project, "contract_review")
    assert plan.order[0] == "fan_out"
    assert plan.order[-1] == "combine"
    assert set(plan.order[1:4]) == {"legal", "finance", "privacy"}
    assert plan.nodes["combine"].preds == ("finance", "legal", "privacy")
    merged = plan.nodes["combine"].output_type
    assert merged is not None
    assert set(merged.properties or {}) == {"finance", "legal", "privacy"}
    assert plan.nodes["privacy"].model == ModelRef("ollama", "llama3.2", alias="local")


def test_loop_body_is_its_own_plan(project: Project) -> None:
    plan = plan_for(project, "review_loop")
    loop = plan.nodes["review"]
    assert loop.body is not None
    assert loop.body.order == ("writer", "critic")
    assert [e.source for e in loop.exprs] == ["$critic.approved"]
    out = loop.output_type
    assert out is not None
    assert out.lookup(("writer", "draft")).kind == "string"  # type: ignore[union-attr]
    assert out.lookup(("rounds",)).kind == "integer"  # type: ignore[union-attr]
    research = plan.nodes["research"].agent
    assert research is not None
    assert research.tools == ["web_search"]
    assert research.limits.max_steps == 4


def test_map_branch_transform_and_output_nodes(project: Project) -> None:
    plan = plan_for(project, "digest")
    summarise = plan.nodes["summarise"]
    assert summarise.body is not None
    assert summarise.body.order == ("node",)
    assert summarise.output_type is not None
    assert summarise.output_type.kind == "array"
    assert [e.source for e in plan.nodes["triage"].exprs] == ["$inputs.urgent == true"]
    assert set(plan.nodes["triage"].succs) == {"approve", "digest"}
    assert plan.outputs == {"summary": "$digest.text"}
    assert plan.secrets == frozenset({"openai", "hooks"})
    assert plan.nodes["search"].output_type is not None
