"""Deterministic nodes: branch, merge, parallel, input, output, transform and human_approval."""

from __future__ import annotations

import inspect
from typing import Any, cast

from texoflow.compile.expr import evaluate_condition
from texoflow.nodes.base import ApprovalPending, NodeCall, Rejected
from texoflow.runtime.context import ApprovalRequest, Decision, render, template_variables
from texoflow.runtime.values import ExprScope, resolve
from texoflow.spec.nodes import (
    BranchNode,
    HumanApprovalNode,
    MergeNode,
    OutputNode,
    ParallelNode,
    TransformNode,
)


async def run_branch(call: NodeCall) -> Any:
    spec = cast(BranchNode, call.pn.spec)
    names = ExprScope(call.scope)
    for case, expr in zip(spec.cases, call.pn.exprs, strict=True):
        if evaluate_condition(expr, names):
            return {"goto": case.goto}
    return {"goto": spec.default}


async def run_merge(call: NodeCall) -> Any:
    spec = cast(MergeNode, call.pn.spec)
    finished = [p for p in call.pn.preds if p not in call.scope.skipped]
    if spec.mode == "list":
        return [call.scope.results[p] for p in finished]
    return {p: call.scope.results[p] for p in finished}


async def run_parallel(call: NodeCall) -> Any:
    return resolve(cast(ParallelNode, call.pn.spec).input, call.scope)


async def run_input(call: NodeCall) -> Any:
    return dict(call.scope.inputs)


async def run_output(call: NodeCall) -> Any:
    return resolve(dict(cast(OutputNode, call.pn.spec).values), call.scope)


async def run_transform(call: NodeCall) -> Any:
    spec = cast(TransformNode, call.pn.spec)
    value = resolve(spec.input, call.scope)
    if spec.template is not None:
        text = render(spec.template, template_variables(value), f"Transform '{call.id}' template")
        return {"text": text}
    return resolve(spec.set, call.scope)


async def run_approval(call: NodeCall) -> Any:
    spec = cast(HumanApprovalNode, call.pn.spec)
    value = resolve(spec.input, call.scope)
    ctx = call.ctx
    decision = ctx.decisions.pop(call.id, None)
    if decision is None and ctx.approve is not None:
        request = ApprovalRequest(
            run_id=ctx.run_id, node=call.id, message=_message(spec, call.id), value=value
        )
        answer = ctx.approve(request)
        if inspect.isawaitable(answer):
            answer = await answer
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
