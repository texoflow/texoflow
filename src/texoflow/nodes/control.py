"""Deterministic nodes: branch, merge, parallel, input, output, transform and human_approval."""

from __future__ import annotations

import inspect
from typing import Any, cast

from texoflow.compile.expr import evaluate_condition
from texoflow.errors import RunError
from texoflow.nodes.base import ApprovalPending, NodeCall, Rejected
from texoflow.runtime.context import ApprovalRequest, Decision, render, template_variables
from texoflow.runtime.values import ExprScope, left_empty, resolve
from texoflow.security.redact import redact
from texoflow.spec.nodes import (
    BranchNode,
    HumanApprovalNode,
    MergeNode,
    OutputNode,
    ParallelNode,
    TransformNode,
)


async def run_branch(call: NodeCall) -> Any:
    """The first case whose condition holds decides the next step; else the default."""
    spec = cast(BranchNode, call.pn.spec)
    names = ExprScope(call.scope)
    for case, expr in zip(spec.cases, call.pn.exprs, strict=True):
        if evaluate_condition(expr, names):
            return {"goto": case.goto}
    return {"goto": spec.default}


async def run_merge(call: NodeCall) -> Any:
    """Join the outputs of the steps before this one, leaving out those that did not run."""
    spec = cast(MergeNode, call.pn.spec)
    results = call.scope.results
    finished = [
        p
        for p in call.pn.preds
        if p not in call.scope.skipped
        # A branch that chose another step did not lead here.
        and (p not in call.pn.branches or results[p]["goto"] == call.id)
    ]
    if spec.mode == "list":
        return [results[p] for p in finished]
    return {p: results[p] for p in sorted(finished)}


async def run_parallel(call: NodeCall) -> Any:
    """Pass the input on: the edges leaving this step start its branches together."""
    return resolve(cast(ParallelNode, call.pn.spec).input, call.scope)


async def run_input(call: NodeCall) -> Any:
    """The inputs of the workflow."""
    return dict(call.scope.inputs)


async def run_output(call: NodeCall) -> Any:
    """The values this step sets as outputs."""
    return resolve(dict(cast(OutputNode, call.pn.spec).values), call.scope)


async def run_transform(call: NodeCall) -> Any:
    """Fill in a template, or build an object from other steps' values."""
    spec = cast(TransformNode, call.pn.spec)
    value = resolve(spec.input, call.scope)
    if spec.template is not None:
        names = template_variables(value, left_empty(spec.input, call.scope))
        text = render(spec.template, names, f"Transform '{call.id}' template")
        return {"text": text}
    return resolve(spec.set, call.scope)


async def run_approval(call: NodeCall) -> Any:
    """Take a person's decision on the value, or pause the run until there is one."""
    spec = cast(HumanApprovalNode, call.pn.spec)
    value = resolve(spec.input, call.scope)
    ctx = call.ctx
    decision = ctx.decisions.pop(call.id, None)
    if decision is None and ctx.approve is not None:
        request = ApprovalRequest(
            run_id=ctx.run_id, node=call.id, message=_message(spec, call.id), value=value
        )
        try:
            with ctx.person_asked():
                answer = ctx.approve(request)
            if inspect.isawaitable(answer):
                with ctx.clock.person(call.id):
                    answer = await answer
        except Exception as exc:
            raise RunError(
                f"The approve callback failed: {type(exc).__name__}: {redact(str(exc))[:300]}",
                "Fix the function passed as approve=. Nothing was approved; resume the run after.",
                node=call.id,
                code="approve_failed",
            ) from exc
        decision = answer if isinstance(answer, Decision) else Decision(approved=answer is True)
    if decision is None:
        raise ApprovalPending(
            ApprovalRequest(
                run_id=ctx.run_id, node=call.id, message=_message(spec, call.id), value=value
            )
        )
    approved = decision.approved is True
    output: dict[str, Any] = {"approved": approved, "value": value}
    if decision.note:
        output["note"] = decision.note
    call.meta["approved"] = approved
    if not approved and spec.on_reject == "stop":
        raise Rejected(call.id, output)
    return output


def _message(spec: HumanApprovalNode, node: str) -> str:
    return spec.message or spec.description or f"Approve the result of '{node}'?"
