"""The determinism score shown in the editor (PLAN E-8)."""

from __future__ import annotations

from typing import Any

from texoflow.compile.score import determinism
from texoflow.spec.flow import FlowSpec


def flow(nodes: dict[str, Any]) -> FlowSpec:
    return FlowSpec.model_validate({"version": 1, "name": "f", "nodes": nodes})


AGENT = {"type": "agent", "agent": "researcher"}
LLM = {"type": "llm", "model": "fast", "prompt": "Sort it."}
APPROVAL = {"type": "human_approval"}


def test_only_fixed_steps_score_100() -> None:
    found = determinism(flow({"a": {"type": "input"}, "b": APPROVAL}))
    assert found.as_json() == {"score": 100, "fixed": 2, "bounded": 0, "agentic": 0}


def test_only_agents_score_0() -> None:
    assert determinism(flow({"a": AGENT, "b": AGENT})).score == 0


def test_a_model_call_counts_half() -> None:
    # (1 fixed + 0.5 bounded + 0 agentic) / 3 = 50
    found = determinism(flow({"a": {"type": "input"}, "b": LLM, "c": AGENT}))
    assert (found.score, found.fixed, found.bounded, found.agentic) == (50, 1, 1, 1)


def test_routers_are_bounded() -> None:
    router = {"type": "router", "agents": ["a", "b"]}
    assert determinism(flow({"r": router})).bounded == 1


def test_steps_inside_loops_and_maps_count_and_the_container_does_not() -> None:
    loop = {"type": "loop", "max_rounds": 3, "nodes": {"w": AGENT, "c": LLM}}
    each = {"type": "map", "over": "$inputs.items", "node": AGENT}
    found = determinism(flow({"rounds": loop, "each": each, "end": APPROVAL}))
    assert (found.fixed, found.bounded, found.agentic) == (1, 1, 2)
    assert found.steps == 4


def test_the_score_rounds_to_a_whole_number() -> None:
    # 2 fixed of 3: 66.67 -> 67
    assert determinism(flow({"a": APPROVAL, "b": APPROVAL, "c": AGENT})).score == 67
