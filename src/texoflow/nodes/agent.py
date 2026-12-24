"""``agent`` runs one agent's tool loop; ``router`` picks one agent and runs it."""

from __future__ import annotations

from typing import Any, cast

from texoflow.agents.loop import run_agent
from texoflow.agents.router import choose
from texoflow.errors import RunError
from texoflow.nodes.base import NodeCall
from texoflow.runtime.values import resolve
from texoflow.spec.nodes import AgentNode, RouterNode


async def run_agent_node(call: NodeCall) -> Any:
    """Run an agent's tool loop, inside the step's own limits."""
    agent = call.pn.agent
    if agent is None:  # pragma: no cover - the compiler resolves every agent
        raise RunError(f"Node '{call.id}' has no agent.", "Set agent:.", node=call.id)
    value = resolve(cast(AgentNode, call.pn.spec).input, call.scope)
    result = await run_agent(
        call.ctx,
        agent,
        value,
        budget=call.budget,
        node=call.id,
        model=call.model,
        untrusted_input=call.pn.untrusted_input,
    )
    call.meta.update(steps=result.steps, tool_calls=result.tool_calls)
    return result.output


async def run_router(call: NodeCall) -> Any:
    """Choose one agent for the input, then run it."""
    spec = cast(RouterNode, call.pn.spec)
    value = resolve(spec.input, call.scope)
    picked = await choose(
        call.ctx,
        agents=call.pn.agents,
        rules=spec.rules,
        exprs=call.pn.exprs,
        scope=call.scope,
        value=value,
        model=call.model,
        default=spec.default,
        budget=call.budget,
        node=call.id,
        untrusted=call.pn.untrusted_input,
    )
    call.meta.update(agent=picked.agent, chosen_by=picked.by, reason=picked.reason)
    chosen = call.pn.agents[picked.agent]
    result = await run_agent(
        call.ctx,
        chosen,
        value,
        budget=call.budget,
        node=call.id,
        untrusted_input=call.pn.untrusted_input,
    )
    call.meta.update(steps=result.steps, tool_calls=result.tool_calls)
    return result.output
