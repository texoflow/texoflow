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
import contextlib
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from texoflow.compile.plan import Plan, PlanNode
from texoflow.errors import (
    BudgetError,
    ExprError,
    OutcomeUnknown,
    PermissionDenied,
    RunError,
    TexoError,
    ToolUnusable,
)
from texoflow.nodes import HANDLERS, ApprovalPending, NodeCall, Rejected
from texoflow.runtime.budget import Budget
from texoflow.runtime.checkpoints import NodeRecord
from texoflow.runtime.context import ApprovalRequest, RunContext, tools_in_threads, warnings_in
from texoflow.runtime.values import Scope, ensure_json
from texoflow.security.redact import redact, redact_value
from texoflow.spec.nodes import (
    BranchNode,
    HumanApprovalNode,
    LoopNode,
    MapNode,
    MergeNode,
    ToolNode,
)

if TYPE_CHECKING:
    from concurrent.futures import Future

Recorder = Callable[[NodeRecord], None]
TOOL_END_WAIT_S = 30.0
"""How long a failing run waits for tool steps whose thread is still at work."""


@dataclass
class Effort:
    """What a step has taken so far. Kept apart from its result, so a failure has it too."""

    started: float = field(default_factory=time.perf_counter)
    attempts: int = 0
    budget: Budget | None = None
    warnings: list[str] = field(default_factory=list)
    """What to tell the person about it, also when it went well (see ``RunContext.warn``)."""

    @property
    def cost_usd(self) -> float:
        return self.budget.spent if self.budget is not None else 0.0

    @property
    def duration_s(self) -> float:
        return time.perf_counter() - self.started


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
    """How one pass over a graph ended."""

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
    """Any failure as a RunError that names the step and holds no secret."""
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


def _final(error: RunError) -> bool:
    """An error after which nothing may start the step again, not even with the fallback model.

    A limit, a refusal and an unusable tool would only come back. A timeout that left a tool at
    work, or a call whose end nobody knows, could make the tool do its work twice.
    """
    if isinstance(error, BudgetError | PermissionDenied | OutcomeUnknown):
        return True
    unusable = isinstance(error, ToolUnusable) or error.diagnostic.code == "timeout"
    return unusable and not error.retryable


class Executor:
    """Runs plans. One executor can run many plans and nested graphs."""

    async def run_node(self, ctx: RunContext, pn: PlanNode, scope: Scope, budget: Budget) -> Any:
        return (await self.attempt(ctx, pn, scope, budget)).output

    async def attempt(
        self,
        ctx: RunContext,
        pn: PlanNode,
        scope: Scope,
        parent: Budget,
        effort: Effort | None = None,
    ) -> Outcome:
        """Run one node with its retries, timeout and fallback model."""
        effort = effort or Effort()
        with tools_in_threads() as started, warnings_in(effort.warnings):
            return await self._tried(ctx, pn, scope, parent, effort, started)

    async def _tried(  # noqa: PLR0917 - internal; called in one place
        self,
        ctx: RunContext,
        pn: PlanNode,
        scope: Scope,
        parent: Budget,
        effort: Effort,
        started: list[Future[Any]],
    ) -> Outcome:
        """The attempts of one step: with its model, then with its fallback model."""
        spec = pn.spec
        attempts = spec.retry.attempts if spec.retry else 1
        backoff = spec.retry.backoff_s if spec.retry else 0.0
        models = [pn.model, *([pn.fallback] if pn.fallback is not None else [])]
        budget = parent.child(None, f"node '{pn.id}'")
        effort.budget = budget
        error: RunError | None = None
        for index, model in enumerate(models):
            for attempt in range(attempts):
                effort.attempts += 1
                call = NodeCall(ctx, pn, scope, budget, model, self)
                try:
                    output = await self._once(call, started)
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
                        attempts=effort.attempts,
                        cost_usd=budget.spent,
                        duration_s=effort.duration_s,
                        meta=meta,
                    )
                if _final(error):
                    raise error
                if not error.retryable or attempt == attempts - 1:
                    break
                await self._threads_end(started, error)
                ctx.emit("node_retry", pn.id, attempt=effort.attempts, error=error.message)
                await asyncio.sleep(backoff * (2**attempt))
            if index + 1 < len(models) and error is not None:
                await self._threads_end(started, error)
                ctx.emit(
                    "node_retry",
                    pn.id,
                    attempt=effort.attempts,
                    error=error.message,
                    fallback=True,
                )
        if error is None:  # pragma: no cover - the loop above runs at least once
            raise RunError(
                "The step did not run.",
                "This looks like a bug in Texo Flow; please report it with the flow file.",
                node=pn.id,
                code="internal",
            )
        raise error

    @staticmethod
    async def _threads_end(started: list[Future[Any]], error: RunError) -> None:
        """Wait for the tools a failed attempt left behind, before the step is tried again.

        When one item of a map fails, the tools of the others go on in their threads. A second
        attempt beside them would run the same call twice at once. If one does not end, the step
        fails with the error it has. A call to a server that was stopped may have taken effect:
        nothing is tried again after it.
        """
        at_work = [asyncio.wrap_future(call) for call in started if not call.done()]
        try:
            async with asyncio.timeout(TOOL_END_WAIT_S):
                await asyncio.gather(*at_work, return_exceptions=True)
        except TimeoutError:
            raise error from None
        for call in started:
            if call.done() and not call.cancelled():
                unknown = call.exception()
                if isinstance(unknown, OutcomeUnknown):
                    raise unknown from None

    async def _once(self, call: NodeCall, started: list[Future[Any]]) -> Any:
        """One attempt, within the step's time limit."""
        handler = HANDLERS[call.pn.spec.type]
        timeout = call.pn.spec.timeout_s
        if timeout is None:
            output = await handler(call)
        else:
            try:
                async with asyncio.timeout(timeout):
                    output = await handler(call)
            except TimeoutError:
                raise RunError(
                    f"Node '{call.id}' took longer than {timeout:g} s.",
                    "Raise timeout_s on the node, or make its work smaller."
                    + (" A tool may still be finishing in the background." if started else ""),
                    node=call.id,
                    code="timeout",
                    retryable=not started,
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


class _Output(dict[str, Any]):
    """An output in which some fields may be missing: ``$ask.note`` without a note, or ``$merge.b``
    when a branch left ``b`` out. Read by name they are null; the whole has only what there is, and
    ``in`` answers for the whole."""

    def __init__(self, output: dict[str, Any], may_lack: Iterable[str]) -> None:
        super().__init__(output)
        self.may_lack = frozenset(may_lack)

    def __missing__(self, key: str) -> None:
        if key not in self.may_lack:
            raise KeyError(key)


def _readable(node: PlanNode, output: Any) -> Any:
    """A step's output as the steps after it read it."""
    if isinstance(output, dict):
        if isinstance(node.spec, HumanApprovalNode):
            return _Output(output, ["note"])
        if isinstance(node.spec, MergeNode):
            return _Output(output, node.preds)
        if isinstance(node.spec, LoopNode) and node.body is not None:
            steps = node.body.nodes
            return {k: _readable(steps[k], v) if k in steps else v for k, v in output.items()}
    if isinstance(output, list) and isinstance(node.spec, MapNode) and node.body is not None:
        return [_readable(node.body.nodes["node"], item) for item in output]
    return output


def _with_warnings(meta: dict[str, Any], effort: Effort) -> dict[str, Any]:
    """The details of a step as they are saved, with its warnings if there were any."""
    return {**meta, "warnings": effort.warnings} if effort.warnings else meta


def _failed(task: asyncio.Task[Outcome]) -> bool:
    """Whether a finished step has no result (an approval that waits or says no counts too)."""
    return task.cancelled() or task.exception() is not None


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
        self.waiting: Sequence[str] = plan.order
        self.running: dict[asyncio.Task[Outcome], str] = {}
        self.efforts: dict[str, Effort] = {}
        self.outcome = GraphOutcome(results=scope.results)

    def record(self, node: NodeRecord) -> None:
        """Save a node's result; secret values in it are masked in the saved copy only."""
        if self._record is not None:
            self._record(
                replace(node, output=redact_value(node.output), meta=redact_value(node.meta))
            )

    async def run(self, done: dict[str, NodeRecord]) -> GraphOutcome:
        """Run what can run until nothing is left, or until something ends the run.

        Steps in ``done`` keep the results they had.
        """
        for node_id, prior in done.items():
            if node_id in self.plan.nodes and prior.status in {"completed", "skipped"}:
                self.status[node_id] = prior.status
                self.scope.results[node_id] = _readable(self.plan.nodes[node_id], prior.output)
                if prior.status == "skipped":
                    self.scope.skipped.add(node_id)
                elif self.was_rejected(node_id):
                    # Interrupted between saving the "no" and ending the run: it still means no.
                    self.outcome.rejected = node_id
                    return self.outcome
        try:
            self.schedule()
            while self.running:
                if self._record is not None:  # not inside a loop or a map: they are one step
                    self.ctx.clock.steps(self.running.values())
                finished, _ = await asyncio.wait(self.running, return_when=asyncio.FIRST_COMPLETED)
                # Results before failures: a failure ends the run, and what other steps did must
                # be saved by then, or resuming would do (and pay for) it again.
                for task in sorted(finished, key=_failed):
                    if self.settle(task, self.running.pop(task)):
                        return self.outcome
                self.schedule()
        except RunError:
            await self.let_tools_end()
            raise
        finally:
            await self.wind_down()
        return self.outcome

    async def let_tools_end(self) -> None:
        """Give tool steps that work in a thread time to end, so that their result is saved.

        The thread cannot be stopped. Without its result the step would run again on resume.
        """
        at_work = [
            task
            for task, node_id in self.running.items()
            if isinstance(self.plan.nodes[node_id].spec, ToolNode)
            and node_id in self.ctx.threads_started
        ]
        if at_work and self._record is not None:
            await asyncio.wait(at_work, timeout=TOOL_END_WAIT_S)

    async def wind_down(self) -> None:
        """Stop what still runs, and save the steps that ended in the meantime."""
        for task in self.running:
            task.cancel()
        if self.running:
            await asyncio.gather(*self.running, return_exceptions=True)
        for task, node_id in self.running.items():
            if not _failed(task):
                with contextlib.suppress(RunError):  # the run has its error already
                    self.settle(task, node_id)
        self.running.clear()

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
        """Start every node that can run; skip those no active edge reaches.

        One pass is enough: in the plan's order, a node comes after all that lead to it.
        """
        waiting = []
        for node_id in self.waiting:
            if node_id in self.status:  # done before a resume
                continue
            preds = self.plan.nodes[node_id].preds
            before = [self.status.get(p) for p in preds]
            if "pending" in before or "blocked" in before:
                self.status[node_id] = "blocked"  # waits behind an approval
            elif any(status not in {"completed", "skipped"} for status in before):
                waiting.append(node_id)
            elif preds and not any(self.active(p, node_id) for p in preds):
                self.skip(node_id)
            else:
                self.start(node_id)
        self.waiting = waiting

    def skip(self, node_id: str) -> None:
        self.status[node_id] = "skipped"
        self.scope.results[node_id] = None
        self.scope.skipped.add(node_id)
        self.record(NodeRecord(node_id=node_id, status="skipped"))
        self.ctx.emit("node_skipped", node_id)

    def start(self, node_id: str) -> None:
        self.ctx.emit("node_started", node_id)
        effort = self.efforts[node_id] = Effort()
        work = self.executor.attempt(
            self.ctx, self.plan.nodes[node_id], self.scope, self.budget, effort
        )
        self.running[asyncio.create_task(work, name=node_id)] = node_id

    def fail(self, node_id: str, error: RunError) -> None:
        """Record a step that failed, with what it took all the same."""
        effort = self.efforts[node_id]
        self.record(
            NodeRecord(
                node_id=node_id,
                status="failed",
                error=str(error),
                cost_usd=effort.cost_usd,
                attempts=effort.attempts,
                duration_s=effort.duration_s,
                meta=_with_warnings({}, effort),
            )
        )
        if isinstance(error, PermissionDenied):
            self.ctx.emit("permission_denied", node_id, message=error.message)
        self.ctx.emit("node_failed", node_id, error=error.message)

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
        except asyncio.CancelledError:
            # Stopping a run cancels the wait for this task, never this result: only the step's
            # own code (an async tool) can have raised it.
            error = RunError(
                f"Node '{node_id}' cancelled itself.",
                "Check its tool: an asyncio.CancelledError left the tool function.",
                node=node_id,
                code="cancelled",
            )
            self.fail(node_id, error)
            raise error from None
        except RunError as error:
            self.fail(node_id, error)
            raise
        self.status[node_id] = "completed"
        self.scope.results[node_id] = _readable(self.plan.nodes[node_id], result.output)
        self.record(
            NodeRecord(
                node_id=node_id,
                status="completed",
                output=result.output,
                cost_usd=result.cost_usd,
                attempts=result.attempts,
                duration_s=result.duration_s,
                meta=ensure_json(
                    _with_warnings(result.meta, self.efforts[node_id]), f"Node '{node_id}' details"
                ),
            )
        )
        self.ctx.emit(
            "node_finished", node_id, cost_usd=result.cost_usd, duration_s=result.duration_s
        )
        return False
