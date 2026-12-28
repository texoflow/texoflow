"""Parts for agents without tools: one question, with the agent's instructions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from texoflow.export.parts.common import as_text, in_time
from texoflow.export.parts.openai_sdk import Model
from texoflow.export.parts.questions import ask, ask_for_json
from texoflow.security.untrusted import UNTRUSTED_NOTE, wrap


@dataclass(frozen=True)
class Agent:
    """A worker: the model it uses, what it is told, and the form of its answer."""

    name: str
    model: str
    instructions: str
    task: str
    answer: dict[str, Any] | None = None
    check: dict[str, Any] | None = None
    description: str = ""
    timeout: float | None = None


def system_text(agent: Agent, *, untrusted: bool) -> str:
    """Everything the agent is told before it sees its input."""
    parts = [agent.instructions, f"Your task: {agent.task}"]
    if agent.answer:
        fields = ", ".join(agent.answer["properties"])
        parts.append(f"When you are done, reply with only a JSON object with the fields: {fields}.")
    if untrusted:
        parts.append(UNTRUSTED_NOTE)
    return "\n\n".join(parts)


async def run_agent(
    models: dict[str, Model],
    agent: Agent,
    given: Any,
    *,
    model: str | None = None,
    untrusted: bool = False,
) -> Any:
    """The agent's answer to ``given``. ``untrusted`` marks text that may try to mislead it."""
    question = agent.task if given is None else as_text(given)
    if untrusted and given is not None:
        question = wrap(question, "input")
    system = system_text(agent, untrusted=untrusted)
    chosen = models[model or agent.model]
    what = f"Agent '{agent.name}'"
    if agent.answer is None:
        asked = ask(chosen, question, system=system)
        return {"text": await in_time(asked, agent.timeout, what=what)}
    asked = ask_for_json(chosen, question, agent.answer, system=system, check=agent.check)
    return await in_time(asked, agent.timeout, what=what)
