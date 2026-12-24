"""What every node handler receives, and the signals a handler can raise."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from texoflow.compile.plan import Plan, PlanNode
from texoflow.project import ModelRef
from texoflow.runtime.budget import Budget
from texoflow.runtime.context import ApprovalRequest, RunContext
from texoflow.runtime.values import Scope


class Graphs(Protocol):
    """The executor, as seen by nodes that run nested graphs (loop, map)."""

    async def run_graph(
        self, ctx: RunContext, plan: Plan, scope: Scope, budget: Budget
    ) -> dict[str, Any]:
        """Run every step of ``plan`` (one round of a loop); the outputs by step id."""
        ...

    async def run_node(self, ctx: RunContext, pn: PlanNode, scope: Scope, budget: Budget) -> Any:
        """Run one step (one item of a map) with its retries and timeout; its output."""
        ...


@dataclass
class NodeCall:
    """One attempt at running one node."""

    ctx: RunContext
    pn: PlanNode
    scope: Scope
    budget: Budget
    model: ModelRef | None
    """The node's model, or its fallback model on the fallback attempt."""
    graphs: Graphs
    meta: dict[str, Any] = field(default_factory=dict)
    """Extra facts shown in the run history (which agent a router chose, steps, ...)."""

    @property
    def id(self) -> str:
        return self.pn.id


Handler = Callable[[NodeCall], Awaitable[Any]]
"""Runs one kind of step: gets the call, returns the step's output (JSON values only)."""


class ApprovalPending(Exception):  # noqa: N818 - a signal, not an error
    """Raised by a ``human_approval`` node with no decision yet: the run pauses here."""

    def __init__(self, request: ApprovalRequest) -> None:
        super().__init__(request.node)
        self.request = request


class Rejected(Exception):  # noqa: N818 - a signal, not an error
    """Raised when an approval is rejected and the node says ``on_reject: stop``."""

    def __init__(self, node: str, output: Any) -> None:
        super().__init__(node)
        self.node = node
        self.output = output
