"""Reading model replies against an output schema, with one schema-repair retry."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from texoflow.errors import RunError
from texoflow.project import ModelRef
from texoflow.providers.base import ChatRequest, ChatResponse, Message
from texoflow.runtime.budget import Budget
from texoflow.runtime.context import RunContext
from texoflow.runtime.schema import parse_json_reply, problems, with_defaults
from texoflow.spec.fields import FieldSpec, object_of


@dataclass(frozen=True)
class Checked:
    """A reply that was compared with the fields it should have."""

    value: Any = None
    problems: tuple[str, ...] = ()
    cut_off: bool = False
    """The reply does not fit because it ended at the model's length limit."""

    @property
    def ok(self) -> bool:
        return not self.problems


def check_reply(reply: ChatResponse, fields: Mapping[str, FieldSpec]) -> Checked:
    """Parse and validate a reply that should be a JSON object with ``fields``."""
    checked = _check_text(reply.text, fields)
    if checked.ok or not reply.cut_off:
        return checked
    return Checked(problems=("it was cut off at the length limit: keep it shorter",), cut_off=True)


def _check_text(text: str, fields: Mapping[str, FieldSpec]) -> Checked:
    try:
        value = parse_json_reply(text)
    except ValueError as exc:
        return Checked(problems=(str(exc),))
    spec = object_of(dict(fields))
    found = problems(value, spec)
    if found:
        return Checked(value=value, problems=tuple(found))
    return Checked(value=with_defaults(value, spec))


def repair_message(found: tuple[str, ...]) -> Message:
    listing = "\n".join(f"- {p}" for p in found)
    return Message(
        role="user",
        content=(
            "Your reply did not match the required format:\n"
            f"{listing}\n"
            "Reply again with only the corrected JSON object."
        ),
    )


def schema_failure(node: str | None, checked: Checked, who: str) -> RunError:
    """The error for a reply that still does not fit after it was asked for again."""
    if checked.cut_off:
        return RunError(
            f"{who} reply was cut off at the model's length limit, so its JSON is not complete.",
            "Ask for less in one answer (fewer or shorter fields in output_schema, less input at a "
            "time), or use a model that allows longer answers.",
            node=node,
            code="cut_off",
        )
    return RunError(
        f"{who} reply did not match its output_schema after one repair attempt: "
        + "; ".join(checked.problems[:3])
        + ".",
        "Make the prompt clearer about the fields, simplify the output_schema, "
        "or use a stronger model.",
        node=node,
        code="schema",
    )


async def structured(
    ctx: RunContext,
    ref: ModelRef,
    request: ChatRequest,
    *,
    fields: Mapping[str, FieldSpec],
    budget: Budget,
    node: str | None,
    who: str,
) -> tuple[Any, int]:
    """Call the model; if the reply does not fit ``fields``, ask once more with the problems.

    Returns the value and the number of calls made.
    """
    response = await ctx.call_model(ref, request, budget, node)
    checked = check_reply(response, fields)
    if checked.ok:
        return checked.value, 1
    retry = ChatRequest(
        model=request.model,
        messages=(
            *request.messages,
            Message(role="assistant", content=response.text),
            repair_message(checked.problems),
        ),
        output_schema=request.output_schema,
        temperature=request.temperature,
        max_tokens=request.max_tokens,
    )
    response = await ctx.call_model(ref, retry, budget, node)
    checked = check_reply(response, fields)
    if not checked.ok:
        raise schema_failure(node, checked, who)
    return checked.value, 2
