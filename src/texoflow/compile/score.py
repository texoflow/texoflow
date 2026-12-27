"""The determinism score: how much of a workflow gives the same result for the same input.

There are three kinds of step. Fixed steps are plain code; a bounded step is one
model call with a typed answer; an agentic step lets a model choose tools in a loop. Steps inside
a loop or map count one by one, and the container itself does not.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from texoflow.spec.flow import FlowSpec
from texoflow.spec.nodes import AgentNode, LlmNode, LoopNode, MapNode, Node, RouterNode

Kind = Literal["fixed", "bounded", "agentic"]
BOUNDED_WEIGHT = 0.5


@dataclass(frozen=True)
class Determinism:
    """How many steps always do the same, how many ask a model once, and how many are agents."""

    fixed: int
    bounded: int
    agentic: int

    @property
    def steps(self) -> int:
        return self.fixed + self.bounded + self.agentic

    @property
    def score(self) -> int:
        """0 to 100: every step fixed is 100, every step agentic is 0."""
        if self.steps == 0:
            return 100
        return round(100 * (self.fixed + BOUNDED_WEIGHT * self.bounded) / self.steps)

    def as_json(self) -> dict[str, int]:
        return {
            "score": self.score,
            "fixed": self.fixed,
            "bounded": self.bounded,
            "agentic": self.agentic,
        }


def kind_of(node: Node) -> Kind:
    """What kind of step this is. Routers pick from a fixed list, so they are bounded."""
    if isinstance(node, AgentNode):
        return "agentic"
    if isinstance(node, LlmNode | RouterNode):
        return "bounded"
    return "fixed"


def determinism(flow: FlowSpec) -> Determinism:
    counts: dict[Kind, int] = {"fixed": 0, "bounded": 0, "agentic": 0}
    for node in _steps(flow.nodes):
        counts[kind_of(node)] += 1
    return Determinism(counts["fixed"], counts["bounded"], counts["agentic"])


def _steps(nodes: Mapping[str, Node]) -> Iterator[Node]:
    for node in nodes.values():
        if isinstance(node, LoopNode):
            yield from _steps(node.nodes)
        elif isinstance(node, MapNode):
            yield from _steps({"item": node.node})
        else:
            yield node
