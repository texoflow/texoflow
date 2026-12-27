"""Parts for ``router`` steps: a model picks the agent that suits the input."""

from __future__ import annotations

from typing import Any

from texoflow.export.parts.agents import Agent
from texoflow.export.parts.common import StepFailed, as_text, read_answer
from texoflow.export.parts.openai_sdk import Model, chat_for_json, from_model, from_person
from texoflow.export.parts.questions import correction
from texoflow.security.untrusted import UNTRUSTED_NOTE, wrap


async def choose_agent(
    model: Model,
    agents: dict[str, Agent],
    given: Any,
    *,
    default: str | None = None,
    untrusted: bool = False,
) -> str:
    """The key of the agent best suited to ``given``, picked by a model from the descriptions."""
    lines = [f"- {key}: {agent.name}. {agent.description}" for key, agent in agents.items()]
    system = (
        "Choose the one agent best suited to handle the input.\n"
        "Agents:\n" + "\n".join(lines) + "\n\n"
        'Reply with only a JSON object: {"agent": "<agent id>", "reason": "<one sentence>"}.'
    )
    question = as_text(given)
    if untrusted:
        system, question = f"{system}\n\n{UNTRUSTED_NOTE}", wrap(question, "input")
    schema = {
        "type": "object",
        "properties": {
            "agent": {"type": "string", "enum": list(agents)},
            "reason": {"type": "string"},
        },
        "required": ["agent"],
        "additionalProperties": False,
    }
    messages = [from_person(question)]
    for _ in range(2):
        text, cut_off = await chat_for_json(model, messages, schema, system=system)
        choice, wrong = read_answer(text, schema, cut_off=cut_off)
        if not wrong:
            return str(choice["agent"])
        messages += [from_model(text), from_person(correction(wrong))]
    if default is None:
        raise StepFailed("No agent could be chosen for this input.")
    return default
