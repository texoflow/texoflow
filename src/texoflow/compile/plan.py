"""The execution plan: what the runtime executes after every check has passed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from texoflow.compile.expr import Expr
from texoflow.project import ModelRef
from texoflow.spec.agent import AgentBody
from texoflow.spec.fields import FieldSpec
from texoflow.spec.nodes import Node


@dataclass
class PlanNode:
    """One node, with everything the runtime needs already resolved."""

    id: str
    spec: Node
    preds: tuple[str, ...] = ()
    """The steps before this one, in edge order."""
    branches: frozenset[str] = frozenset()
    """Those of ``preds`` that are branches: they may have chosen another step."""
    output_type: FieldSpec | None = None
    """None means the type is not known in advance (``any``)."""
    agent: AgentBody | None = None
    """For agent nodes: the library or inline agent, with per-node overrides applied."""
    agents: dict[str, AgentBody] = field(default_factory=dict)
    """For router nodes: the candidate agents by id."""
    model: ModelRef | None = None
    fallback: ModelRef | None = None
    exprs: tuple[Expr, ...] = ()
    """Parsed conditions: branch cases, router rules, or a loop's ``until``."""
    body: Plan | None = None
    """For loop nodes: the repeated sub-flow. For map nodes: the per-item step."""
    untrusted_input: bool = False
    """For model nodes: the input holds untrusted content, so the model sees it tagged."""


@dataclass
class Plan:
    """A compiled flow (or a loop body): nodes in a valid run order."""

    name: str
    nodes: dict[str, PlanNode]
    order: tuple[str, ...]
    """Topological order; ties keep the order nodes appear in the file."""
    outputs: dict[str, Any] = field(default_factory=dict)
    """Flow output name → the value (usually a reference) that fills it."""
    secrets: frozenset[str] = frozenset()
    """Every secret the flow may use; all are declared in ``permissions.secrets``."""
