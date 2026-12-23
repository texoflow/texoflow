"""The async executor: runs a compiled plan node by node.

- Nodes whose predecessors are all settled start at once, so independent branches run in
  parallel.
- A node runs when every predecessor has finished and at least one of its incoming edges is
  active; otherwise it is skipped. An edge out of a ``branch`` is active only for the chosen
  target.
- Each node gets its retries (exponential backoff), its timeout and its fallback model.
- A ``human_approval`` node without a decision pauses its part of the graph; the rest carries
  on, and the run ends as ``paused``.
- At the top level, every settled node is written to the run store at once, which is what makes
  ``resume`` possible.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from texoflow.compile.plan import Plan, PlanNode
from texoflow.errors import BudgetError, ExprError, PermissionDenied, RunError, TexoError
from texoflow.nodes import HANDLERS, ApprovalPending, NodeCall, Rejected
from texoflow.runtime.budget import Budget
from texoflow.runtime.checkpoints import NodeRecord
from texoflow.runtime.context import ApprovalRequest, RunContext
from texoflow.runtime.values import Scope, ensure_json
from texoflow.security.redact import redact, redact_value
from texoflow.spec.nodes import BranchNode, HumanApprovalNode

Recorder = Callable[[NodeRecord], None]


@dataclass
class Outcome:
    """A finished node: its output and what it took."""

    output: Any
    attempts: int
    cost_usd: float
    duration_s: float
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphOutcome:
    results: dict[str, Any]
    pending: list[ApprovalRequest] = field(default_factory=list)
    rejected: str | None = None
    """The approval node that rejected (``on_reject: stop``), which ends the run."""


def with_node(error: RunError, node: str) -> RunError:
    """The same error, naming the node if it did not already."""
    if error.diagnostic.node is None:
        error.diagnostic = replace(error.diagnostic, node=node)
        error.args = (error.diagnostic.render(),)
    return error


def _convert(error: Exception, node: str) -> RunError:
    if isinstance(error, RunError):
        return with_node(error, node)
    if isinstance(error, ExprError):
        return RunError(error.message, error.fix, node=node, code="expr_eval")
    if isinstance(error, TexoError):
        return RunError(error.message, error.fix, node=node, code=error.diagnostic.code)
    return RunError(
        f"Node '{node}' failed unexpectedly: {type(error).__name__}: {redact(str(error))[:300]}",
        "This looks like a bug in Texo Flow; please report it with the flow file.",
        node=node,
        code="internal",
    )


class Executor:
    """Runs plans. One executor can run many plans and nested graphs."""

    async def run_node(self, ctx: RunContext, pn: PlanNode, scope: Scope, budget: Budget) -> Any:
        return (await self.attempt(ctx, pn, scope, budget)).output

    async def attempt(self, ctx: RunContext, pn: PlanNode, scope: Scope, parent: Budget) -> Outcome:
        """Run one node with its retries, timeout and fallback model."""
        spec = pn.spec
        attempts = spec.retry.attempts if spec.retry else 1
        backoff = spec.retry.backoff_s if spec.retry else 0.0
        models = [pn.model, *([pn.fallback] if pn.fallback is not None else [])]
        budget = parent.child(None, f"node '{pn.id}'", "")
        started = time.perf_counter()
        count = 0
        error: RunError | None = None
        for index, model in enumerate(models):
            for attempt in range(attempts):
                count += 1
                call = NodeCall(ctx, pn, scope, budget, model, self)
                try:
                    output = await self._once(call)
                except (ApprovalPending, Rejected):
                    raise
                except Exception as exc:  # noqa: BLE001 - every failure becomes a RunError
                    error = _convert(exc, pn.id)
                else:
                    meta = dict(call.meta)
                    if index:
                        meta["fallback_model"] = model.alias or model.model if model else None
                    return Outcome(
                        output=output,
                        attempts=count,
                        cost_usd=budget.spent,
                        duration_s=time.perf_counter() - started,
                        meta=meta,
                    )
                if isinstance(error, BudgetError | PermissionDenied):
                    raise error
                if not error.retryable or attempt == attempts - 1:
                    break
                ctx.emit("node_retry", pn.id, attempt=count, error=error.message)
                await asyncio.sleep(backoff * (2**attempt))
            if index + 1 < len(models) and error is not None:
                ctx.emit("node_retry", pn.id, attempt=count, error=error.message, fallback=True)
        if error is None:  # pragma: no cover - the loop above runs at least once
            raise RunError(
                "The step did not run.",
                "This looks like a bug in Texo Flow; please report it with the flow file.",
                node=pn.id,
                code="internal",
            )
        raise error

    async def _once(self, call: NodeCall) -> Any:
        handler = HANDLERS[call.pn.spec.type]
        timeout = call.pn.spec.timeout_s
        if timeout is None:
            output = await handler(call)
        else:
            try:
                async with asyncio.timeout(timeout):
                    output = await handler(call)
            except TimeoutError:
                in_thread = call.id in call.ctx.threads_started
                raise RunError(
                    f"Node '{call.id}' took longer than {timeout:g} s.",
                    "Raise timeout_s on the node, or make its work smaller."
                    + (
                        " A Python tool may still be finishing in the background."
                        if in_thread
                        else ""
                    ),
                    node=call.id,
                    code="timeout",
                    retryable=not in_thread,
                ) from None
        return ensure_json(output, f"Node '{call.id}' output")

    async def run_graph(
        self, ctx: RunContext, plan: Plan, scope: Scope, budget: Budget
    ) -> dict[str, Any]:
        """Run a nested graph (a loop body). Returns every node's output."""
        outcome = await self.graph(ctx, plan, scope, budget)
        if outcome.pending or outcome.rejected:  # pragma: no cover - the compiler forbids this
            raise RunError(
                "An approval inside a loop or map cannot pause the run.",
                "Move the human_approval node outside the loop or map.",
                code="approval_nested",
            )
        return outcome.results

    async def graph(
        self,
        ctx: RunContext,
        plan: Plan,
        scope: Scope,
        budget: Budget,
        *,
        record: Recorder | None = None,
        done: dict[str, NodeRecord] | None = None,
    ) -> GraphOutcome:
        """Run every node of ``plan`` that can run. ``done`` holds results from an earlier run."""
        return await _Scheduler(self, ctx, plan, scope, budget, record).run(done or {})


class _Scheduler:
    """One pass over one graph: starts nodes as soon as they can run, records each result."""

    def __init__(  # noqa: PLR0917 - internal; built in one place
        self,
        executor: Executor,
        ctx: RunContext,
        plan: Plan,
        scope: Scope,
        budget: Budget,
        record: Recorder | None,
    ) -> None:
        self.executor = executor
        self.ctx = ctx
        self.plan = plan
        self.scope = scope
        self.budget = budget
        self._record = record
        self.status: dict[str, str] = {}
        self.running: dict[asyncio.Task[Outcome], str] = {}
        self.outcome = GraphOutcome(results=scope.results)

    def record(self, node: NodeRecord) -> None:
        """Save a node's result; secret values in it are masked in the saved copy only."""
        if self._record is not None:
            self._record(
                replace(node, output=redact_value(node.output), meta=redact_value(node.meta))
            )

    async def run(self, done: dict[str, NodeRecord]) -> GraphOutcome:
        for node_id, prior in done.items():
            if node_id in self.plan.nodes and prior.status in {"completed", "skipped"}:
                self.status[node_id] = prior.status
                self.scope.results[node_id] = prior.output
                if prior.status == "skipped":
                    self.scope.skipped.add(node_id)
                elif self.was_rejected(node_id):
                    # Interrupted between saving the "no" and ending the run: it still means no.
                    self.outcome.rejected = node_id
                    return self.outcome
        try:
            self.schedule()
            while self.running:
                finished, _ = await asyncio.wait(self.running, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    if self.settle(task, self.running.pop(task)):
                        return self.outcome
                self.schedule()
        finally:
            for task in self.running:
                task.cancel()
            if self.running:
                await asyncio.gather(*self.running, return_exceptions=True)
        return self.outcome

    def was_rejected(self, node_id: str) -> bool:
        """Whether a saved approval step was answered with anything but yes, and ends the run."""
        spec = self.plan.nodes[node_id].spec
        if not isinstance(spec, HumanApprovalNode) or spec.on_reject != "stop":
            return False
        saved = self.scope.results.get(node_id)
        return not (isinstance(saved, dict) and saved.get("approved") is True)

    def active(self, pred: str, node: str) -> bool:
        """Whether the edge ``pred -> node`` carries control (branches choose one target)."""
        if self.status.get(pred) != "completed":
            return False
        if isinstance(self.plan.nodes[pred].spec, BranchNode):
            chosen = (self.scope.results.get(pred) or {}).get("goto")
            return bool(chosen == node)
        return True

    def schedule(self) -> None:
        """Start every node that can run; skip those no active edge reaches."""
        changed = True
        while changed:
            changed = False
            for node_id in self.plan.order:
                if node_id in self.status or node_id in self.running.values():
                    continue
                preds = self.plan.nodes[node_id].preds
                if any(self.status.get(p) in {"pending", "blocked"} for p in preds):
                    self.status[node_id] = "blocked"  # waits behind an approval
                    changed = True
                elif not all(self.status.get(p) in {"completed", "skipped"} for p in preds):
                    continue
                elif preds and not any(self.active(p, node_id) for p in preds):
                    self.skip(node_id)
                    changed = True
                else:
                    self.start(node_id)

    def skip(self, node_id: str) -> None:
        self.status[node_id] = "skipped"
        self.scope.results[node_id] = None
        self.scope.skipped.add(node_id)
        self.record(NodeRecord(node_id=node_id, status="skipped"))
        self.ctx.emit("node_skipped", node_id)

    def start(self, node_id: str) -> None:
        self.ctx.emit("node_started", node_id)
        work = self.executor.attempt(self.ctx, self.plan.nodes[node_id], self.scope, self.budget)
        self.running[asyncio.create_task(work, name=node_id)] = node_id

    def settle(self, task: asyncio.Task[Outcome], node_id: str) -> bool:
        """Record a finished task. True when the run must stop here (an approval rejected)."""
        try:
            result = task.result()
        except ApprovalPending as pause:
            self.status[node_id] = "pending"
            self.outcome.pending.append(pause.request)
            meta = {"message": pause.request.message}
            # The value is saved (secrets masked) so a person can still see it before answering
            # later, from another process.
            value = pause.request.value
            self.record(NodeRecord(node_id=node_id, status="pending", output=value, meta=meta))
            self.ctx.emit("approval_needed", node_id, message=pause.request.message)
            return False
        except Rejected as rejected:
            self.status[node_id] = "completed"
            self.scope.results[node_id] = rejected.output
            self.record(
                NodeRecord(
                    node_id=node_id,
                    status="completed",
                    output=rejected.output,
                    attempts=1,
                    meta={"approved": False},
                )
            )
            self.ctx.emit("node_finished", node_id, approved=False)
            self.outcome.rejected = node_id
            return True
        except RunError as error:
            self.record(NodeRecord(node_id=node_id, status="failed", error=str(error)))
            if isinstance(error, PermissionDenied):
                self.ctx.emit("permission_denied", node_id, message=error.message)
            self.ctx.emit("node_failed", node_id, error=error.message)
            raise
        self.status[node_id] = "completed"
        self.scope.results[node_id] = result.output
        self.record(
            NodeRecord(
                node_id=node_id,
                status="completed",
                output=result.output,
                cost_usd=result.cost_usd,
                attempts=result.attempts,
                duration_s=result.duration_s,
                meta=ensure_json(result.meta, f"Node '{node_id}' details"),
            )
        )
        self.ctx.emit(
            "node_finished", node_id, cost_usd=result.cost_usd, duration_s=result.duration_s
        )
        return False
