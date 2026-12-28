"""Parts for agents that call functions or hand work to other agents."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from texoflow.export.parts.common import (
    NoMoreTries,
    StepFailed,
    as_text,
    in_time,
    problems,
    read_answer,
    warn_of_half,
    whole,
    with_defaults,
)
from texoflow.export.parts.openai_sdk import Model, from_person
from texoflow.export.parts.openai_sdk_tools import chat_with_tools, from_tools
from texoflow.export.parts.questions import correction
from texoflow.export.parts.tool_calls import ToolCall
from texoflow.export.parts.tools import Functions, Tool, ToolFailed, call_tool
from texoflow.security.untrusted import UNTRUSTED_NOTE, wrap


@dataclass(frozen=True)
class Agent:
    """A worker: the model it uses, what it is told, the form of its answer, and its tools."""

    name: str
    model: str
    instructions: str
    task: str
    answer: dict[str, Any] | None = None
    check: dict[str, Any] | None = None
    description: str = ""
    timeout: float | None = None
    tools: tuple[Tool, ...] = ()
    delegates: dict[str, Agent] = field(default_factory=dict)
    max_steps: int = 8
    max_delegations: int = 4
    # For an agent that others hand work to: what it takes, and what comes from outside.
    takes: dict[str, Any] | None = None
    takes_check: dict[str, Any] | None = None
    untrusted_input: bool = False
    untrusted_answer: bool = False


@dataclass
class Work:
    """How far an agent got."""

    answer: Any = None
    steps: int = 0
    untrusted: bool = False
    delegations: int = 0


async def run_agent(
    models: dict[str, Model],
    agent: Agent,
    given: Any,
    *,
    model: str | None = None,
    untrusted: bool = False,
) -> Any:
    """The agent's answer to ``given``. ``untrusted`` marks text that may try to mislead it."""
    chosen = models[model or agent.model]
    work = Work(untrusted=untrusted)
    await _work(models, agent, given, work, model=chosen, max_steps=agent.max_steps, depth=0)
    return work.answer


async def _work(
    models: dict[str, Model],
    agent: Agent,
    given: Any,
    work: Work,
    *,
    model: Model,
    max_steps: int,
    depth: int,
) -> None:
    """What the agent does, within its time limit."""
    rounds = _rounds(models, agent, given, work, model=model, max_steps=max_steps, depth=depth)
    await in_time(rounds, agent.timeout, Functions(), what=f"Agent '{agent.name}'")


async def _rounds(
    models: dict[str, Model],
    agent: Agent,
    given: Any,
    work: Work,
    *,
    model: Model,
    max_steps: int,
    depth: int,
) -> None:
    """Calls the model until it gives an answer, running the functions it asks for."""
    question = agent.task if given is None else as_text(given)
    if work.untrusted and given is not None:
        question = wrap(question, "input")
    system = system_text(agent, untrusted=work.untrusted)
    offered = _offered(agent, depth)
    messages = [from_person(question)]
    corrected = False
    while True:
        if work.steps >= max_steps:
            raise NoMoreTries(f"Agent '{agent.name}' used all its {max_steps} steps.")
        work.steps += 1
        reply = await chat_with_tools(model, messages, offered, system=system, schema=agent.answer)
        messages.append(reply.message)
        if reply.calls:
            results = []
            for number, call in enumerate(reply.calls):
                result = json.dumps({"error": _TOO_MANY})
                if number < 16:
                    left = max_steps - work.steps
                    result = await _answer(models, agent, call, work, left=left, depth=depth)
                results.append((call, result))
            messages += from_tools(results)
            continue
        if agent.answer is None:
            if reply.cut_off:
                warn_of_half(model.name)
            work.answer = {"text": whole(reply.text)}
            return
        form = agent.check or agent.answer
        work.answer, wrong = read_answer(reply.text, form, cut_off=reply.cut_off)
        if not wrong:
            return
        if corrected:
            listing = "; ".join(wrong[:3])
            raise StepFailed(
                f"The answer of agent '{agent.name}' did not fit its schema, twice: {listing}."
            )
        corrected = True
        messages.append(from_person(correction(wrong)))


_TOO_MANY = "Too many tool calls in one step; ask for this again. It was not run."


def system_text(agent: Agent, *, untrusted: bool) -> str:
    """Everything the agent is told before it sees its input."""
    parts = [agent.instructions, f"Your task: {agent.task}"]
    if agent.answer:
        fields = ", ".join(agent.answer["properties"])
        parts.append(f"When you are done, reply with only a JSON object with the fields: {fields}.")
    if untrusted or agent.delegates or any(tool.untrusted for tool in agent.tools):
        parts.append(UNTRUSTED_NOTE)
    return "\n\n".join(parts)


def _offered(agent: Agent, depth: int) -> list[dict[str, Any]]:
    """The functions a model may call: the agent's tools, and the agents it may ask."""
    offered = [
        {
            "name": tool.name,
            "description": tool.description or tool.name,
            "parameters": tool.takes or {"type": "object", "additionalProperties": True},
        }
        for tool in agent.tools
    ]
    request = {
        "type": "object",
        "properties": {"request": {"type": "string"}},
        "required": ["request"],
    }
    if depth < 3:
        offered += [
            {
                "name": f"agent__{key}",
                "description": f"Ask {other.name}: {other.description}",
                "parameters": other.takes or request,
            }
            for key, other in agent.delegates.items()
        ]
    return offered


async def _answer(
    models: dict[str, Model], agent: Agent, call: ToolCall, work: Work, *, left: int, depth: int
) -> str:
    """Do what the model asks for, if this agent may. The model reads what comes back."""
    if call.name.startswith("agent__"):
        return await _delegate(models, agent, call, work, left=left, depth=depth)
    tools = {tool.name: tool for tool in agent.tools}
    if call.name not in tools:
        allowed = ", ".join(tools) or "none"
        return json.dumps(
            {"error": f"Tool '{call.name}' is not allowed for this agent. Allowed: {allowed}."}
        )
    tool = tools[call.name]
    try:
        text = _cut(json.dumps(await call_tool(tool, call.arguments), ensure_ascii=False))
    except ToolFailed as error:
        return json.dumps({"error": error.for_model})
    except StepFailed as error:
        return json.dumps({"error": str(error)})
    if tool.untrusted:
        work.untrusted = True
        return wrap(text, f"tool {tool.name}")
    return text


async def _delegate(
    models: dict[str, Model], agent: Agent, call: ToolCall, work: Work, *, left: int, depth: int
) -> str:
    """Hand a piece of work to another agent. Its steps count as steps of the one who asks."""
    key = call.name.removeprefix("agent__")
    if key not in agent.delegates or depth >= 3:
        return json.dumps({"error": f"Delegating to '{key}' is not allowed here."})
    if work.delegations >= agent.max_delegations:
        return json.dumps({"error": f"The delegation limit ({agent.max_delegations}) is reached."})
    work.delegations += 1
    other = agent.delegates[key]
    given: Any = call.arguments
    if other.takes is None and set(given) == {"request"}:
        given = given["request"]
    form = other.takes_check or other.takes
    if form and (wrong := problems(given, form)):
        return json.dumps({"error": f"Bad input for {key}: {'; '.join(wrong)}."})
    given = with_defaults(given, form)
    theirs = Work(untrusted=work.untrusted or other.untrusted_input)
    limit = min(left, other.max_steps)
    model = models[other.model]
    await _work(models, other, given, theirs, model=model, max_steps=limit, depth=depth + 1)
    work.steps += theirs.steps
    text = _cut(json.dumps(theirs.answer, ensure_ascii=False))
    if theirs.untrusted or other.untrusted_answer:
        work.untrusted = True
        return wrap(text, f"agent {key}")
    return text


def _cut(text: str) -> str:
    """A long result is cut: all of it would go to the model."""
    return text if len(text) <= 20_000 else text[:20_000] + " …(cut: the result was too long)"
