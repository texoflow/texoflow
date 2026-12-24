"""``map`` runs one step for every item of a list; ``loop`` repeats a sub-flow for some rounds."""

from __future__ import annotations

import asyncio
from typing import Any, cast

from texoflow.compile.expr import evaluate_condition
from texoflow.errors import RunError
from texoflow.nodes.base import NodeCall
from texoflow.runtime.values import ExprScope, resolve
from texoflow.spec.nodes import LoopNode, MapNode


async def run_map(call: NodeCall) -> Any:
    """Run the inner step for every item, side by side; the outputs in the items' order."""
    spec = cast(MapNode, call.pn.spec)
    body = call.pn.body
    if body is None:  # pragma: no cover - the compiler always builds the step
        raise RunError(f"Map node '{call.id}' has no step.", "Set node:.", node=call.id)
    items = resolve(spec.over, call.scope)
    if not isinstance(items, list):
        raise RunError(
            f"Map node '{call.id}' runs over {spec.over}, which is not a list at run time.",
            "Point 'over' at a list.",
            node=call.id,
            code="map_not_list",
        )
    if len(items) > spec.max_items:
        raise RunError(
            f"Map node '{call.id}' got {len(items)} items; max_items is {spec.max_items}.",
            "Raise max_items on the node, or pass fewer items.",
            node=call.id,
            code="too_many_items",
        )
    step = body.nodes["node"]
    gate = asyncio.Semaphore(spec.concurrency)

    async def one(item: Any) -> Any:
        async with gate:
            scope = call.scope.child(item=item)
            return await call.graphs.run_node(call.ctx, step, scope, call.budget)

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(item)) for item in items]
    except ExceptionGroup as failed:
        raise _first(failed) from None
    call.meta["items"] = len(items)
    return [task.result() for task in tasks]


async def run_loop(call: NodeCall) -> Any:
    """Repeat the inner steps until the condition holds or the rounds are used up."""
    spec = cast(LoopNode, call.pn.spec)
    body = call.pn.body
    if body is None:  # pragma: no cover - the compiler always builds the body
        raise RunError(f"Loop '{call.id}' has no nodes.", "Add nodes:.", node=call.id)
    loop_input = resolve(spec.input, call.scope)
    last: dict[str, Any] = dict.fromkeys(body.nodes)
    until = call.pn.exprs[0] if call.pn.exprs else None
    rounds = 0
    stopped = "max_rounds"
    for rounds in range(1, spec.max_rounds + 1):
        scope = call.scope.child(loop={"round": rounds, "input": loop_input, "last": last})
        last = await call.graphs.run_graph(call.ctx, body, scope, call.budget)
        if until is not None and evaluate_condition(until, ExprScope(scope)):
            stopped = "until"
            break
    call.meta.update(rounds=rounds, stopped=stopped)
    return {"rounds": rounds, **last}


def _first(group: BaseExceptionGroup[BaseException]) -> BaseException:
    """The first real error inside a (possibly nested) exception group."""
    error: BaseException = group
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error
