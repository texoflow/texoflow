"""Choosing one agent: rules first, then a model reading the agents' descriptions, then default."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from texoflow.compile.expr import Expr, evaluate_condition
from texoflow.errors import RunError
from texoflow.project import ModelRef
from texoflow.providers.base import ChatRequest, Message
from texoflow.runtime.budget import Budget
from texoflow.runtime.context import RunContext, as_text
from texoflow.runtime.replies import check_reply, repair_message
from texoflow.runtime.schema import object_schema
from texoflow.runtime.values import ExprScope, Scope
from texoflow.security.untrusted import with_note, wrap
from texoflow.spec.agent import AgentBody
from texoflow.spec.fields import FieldSpec
from texoflow.spec.nodes import RouterRule


@dataclass(frozen=True)
class Choice:
    """The agent that was picked, and how."""

    agent: str
    by: Literal["rule", "model", "default"]
    reason: str = ""


def _choice_fields(agent_ids: Sequence[str]) -> dict[str, FieldSpec]:
    return {
        "agent": FieldSpec(enum=list(agent_ids)),
        "reason": FieldSpec(type="string", required=False),
    }


def _prompt(agents: Mapping[str, AgentBody]) -> str:
    lines = [f"- {agent_id}: {a.name}. {a.description}" for agent_id, a in agents.items()]
    return (
        "Choose the one agent best suited to handle the input.\n"
        "Agents:\n" + "\n".join(lines) + "\n\n"
        'Reply with only a JSON object: {"agent": "<agent id>", "reason": "<one sentence>"}.'
    )


async def choose(
    ctx: RunContext,
    *,
    agents: Mapping[str, AgentBody],
    rules: Sequence[RouterRule],
    exprs: Sequence[Expr],
    scope: Scope,
    value: Any,
    model: ModelRef | None,
    default: str | None,
    budget: Budget,
    node: str,
    untrusted: bool = False,
) -> Choice:
    """Pick one agent: the first rule that holds, else the model's choice, else the default."""
    for rule, expr in zip(rules, exprs, strict=True):
        if evaluate_condition(expr, ExprScope(scope)):
            return Choice(rule.agent, "rule", f"rule: {rule.when}")
    if model is not None:
        picked = await _ask_model(
            ctx,
            agents=agents,
            value=value,
            model=model,
            budget=budget,
            node=node,
            untrusted=untrusted,
        )
        if picked is not None:
            return picked
    if default is not None:
        return Choice(default, "default")
    raise RunError(
        f"Router '{node}' could not choose an agent.",
        "Add default: <agent id>, or a rule that matches this input.",
        node=node,
        code="router",
    )


async def _ask_model(
    ctx: RunContext,
    *,
    agents: Mapping[str, AgentBody],
    value: Any,
    model: ModelRef,
    budget: Budget,
    node: str,
    untrusted: bool,
) -> Choice | None:
    """Let a model pick, with one second try. None if neither answer names one of the agents."""
    fields = _choice_fields(list(agents))
    system = _prompt(agents)
    text = as_text(value)
    if untrusted:
        system, text = with_note(system), wrap(text, "input")
    messages: list[Message] = [
        Message(role="system", content=system),
        Message(role="user", content=text),
    ]
    for attempt in range(2):
        request = ChatRequest(
            model=model.model, messages=tuple(messages), output_schema=object_schema(fields)
        )
        response = await ctx.call_model(model, request, budget, node)
        checked = check_reply(response, fields)
        if checked.ok:
            return Choice(checked.value["agent"], "model", str(checked.value.get("reason") or ""))
        if attempt == 0:
            messages.append(Message(role="assistant", content=response.text))
            messages.append(repair_message(checked.problems))
    return None
