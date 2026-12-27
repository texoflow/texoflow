"""Parts for calling Python functions, from a step or on behalf of a model."""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from texoflow.export.parts.common import StepFailed, complete, fitting, plain_json, problems


@dataclass(frozen=True)
class Tool:
    """A Python function that the workflow, or an agent, may call."""

    name: str
    function: Callable[..., Any]
    description: str = ""
    takes: dict[str, Any] | None = None
    check: dict[str, Any] | None = None
    untrusted: bool = False


class ToolFailed(StepFailed):
    """A function raised an error. Its text is for people: a model only learns its kind."""

    def __init__(self, tool: Tool, error: Exception) -> None:
        super().__init__(f"Tool '{tool.name}' failed: {type(error).__name__}: {error}", again=True)
        self.for_model = f"Tool '{tool.name}' failed ({type(error).__name__})."


async def call_tool(tool: Tool, given: Any, *, gives: dict[str, Any] | None = None) -> Any:
    """Call a function and return its result, which has to fit ``gives`` where that is known.

    A plain function runs in a thread, so that other steps go on meanwhile.
    """
    form = tool.check or tool.takes
    if form:
        given = {} if given is None else given
        if wrong := problems(given, form):
            raise StepFailed(
                f"Tool '{tool.name}' was given input that does not match its input_schema: "
                f"{'; '.join(wrong[:3])}."
            )
        # Null for an optional field means "left out": the function's own default counts.
        needed = form.get("required", ())
        given = complete(given, form, nulls=False)
        given = {name: v for name, v in given.items() if v is not None or name in needed}
    given = copy.deepcopy(given)
    named = given if isinstance(given, dict) else {}
    unnamed = [] if given is None or isinstance(given, dict) else [given]
    try:
        if inspect.iscoroutinefunction(tool.function):
            result = await tool.function(*unnamed, **named)
        else:
            result = await asyncio.to_thread(tool.function, *unnamed, **named)
            if inspect.isawaitable(result):
                result = await result
    except StepFailed:
        raise
    except Exception as error:
        raise ToolFailed(tool, error) from error
    try:
        plain = plain_json(result)
    except (TypeError, ValueError) as error:
        raise StepFailed(f"Tool '{tool.name}' did not return plain JSON data ({error}).") from None
    return fitting(plain, gives, f"What tool '{tool.name}' returned") if gives else plain
