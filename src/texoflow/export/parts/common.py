"""Parts that every target shares: running steps, reading values, checking answers."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import nullcontext
from typing import Any


class StepFailed(Exception):
    """A step could not do its work. ``again`` says whether trying again can help."""

    def __init__(self, message: str, *, again: bool = False) -> None:
        super().__init__(message)
        self.again = again


class NoMoreTries(StepFailed):
    """A failure after which nothing may be tried again, not even with another model."""


def or_default(value: Any, default: Any) -> Any:
    """An input that was not given, or an output whose step was left out, has its default."""
    return default if value is None else value


def of_type(value: Any, kind: str, what: str) -> Any:
    """An input of the workflow, or an error if it is of another type."""
    try:
        value = plain_json(value)
    except (TypeError, ValueError) as error:
        raise StepFailed(f"{what} is not plain JSON data ({error}).") from None
    if not _IS_KIND[kind](value):
        raise StepFailed(f"{what} should be {kind}, got {_kind_of(value)}.")
    return int(value) if kind == "integer" else value  # 3.0 is a whole number in JSON


# ---------------------------------------------------------------- running steps


async def together(*steps: Coroutine[Any, Any, Any]) -> list[Any]:
    """Run steps side by side. When one fails, the others stop and its error is raised."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(step) for step in steps]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    return [task.result() for task in tasks]


async def for_each(
    items: Any, step: Callable[[Any], Awaitable[Any]], *, at_once: int, at_most: int
) -> list[Any]:
    """``step(item)`` for every item, a few at a time. The results keep the items' order."""
    if not isinstance(items, list):
        raise StepFailed(f"Expected a list to go through, got {type(items).__name__}.")
    if len(items) > at_most:
        raise StepFailed(f"Got {len(items)} items; at most {at_most} are allowed here.")
    gate = asyncio.Semaphore(at_once)

    async def one(item: Any) -> Any:
        async with gate:
            return await step(item)

    return await together(*[one(item) for item in items])


async def with_retries(
    step: Callable[..., Awaitable[Any]],
    *models: str,
    times: int = 1,
    wait: float = 1.0,
    timeout: float | None = None,
    functions: Any = None,
) -> Any:
    """``step()``, tried again when the error may pass (a busy server), waiting longer each time.

    With ``models``, ``step(model)``: the next model takes over when one keeps failing.
    ``functions=Functions()`` is for steps that may run plain Python functions. Those cannot be
    stopped: after a timeout, a step that started one is not tried again, and before any other
    second try the first call has to be over.
    """
    choices: list[tuple[str, ...]] = [(model,) for model in models] or [()]
    for number, choice in enumerate(choices, 1):
        for attempt in range(1, times + 1):
            try:
                return await in_time(step(*choice), timeout, functions)
            except NoMoreTries:
                raise
            except Exception as error:
                last = attempt == times or not may_pass(error)
                if last and number == len(choices):
                    raise
                if functions is not None and not await functions.ended():
                    raise
                if last:
                    break
            await asyncio.sleep(wait * 2 ** (attempt - 1))
    raise NoMoreTries("The step was not tried.")


async def in_time(
    work: Awaitable[Any], timeout: float | None, functions: Any = None, *, what: str = "The step"
) -> Any:
    """The result of ``work``, or an error when it takes too long."""
    try:
        async with asyncio.timeout(timeout):
            with functions.noted() if functions is not None else nullcontext():
                return await work
    except TimeoutError:
        message = f"{what} did not end in time."
        if functions is not None and functions.started:
            raise NoMoreTries(message) from None
        raise StepFailed(message, again=True) from None


def may_pass(error: Exception) -> bool:
    """Whether trying again can help: no connection, no answer in time, or a busy server."""
    if isinstance(error, StepFailed):
        return error.again
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if isinstance(status, int):
        return status in {408, 409, 425, 429, 500, 502, 503, 504, 529}
    name = type(error).__name__
    lost = {"ConnectError", "ReadError", "WriteError", "RemoteProtocolError"}
    return "Timeout" in name or "Connection" in name or name in lost


# ---------------------------------------------------------------- values


def get(value: Any, *path: str) -> Any:
    """What lies at ``path`` inside a value; ``None`` if a part on the way there is ``None``."""
    for name in path:
        if value is None:
            return None
        try:
            value = value[int(name)] if isinstance(value, list) else value[name]
        except (LookupError, TypeError, ValueError):
            raise StepFailed(f"There is no '{name}' in a {type(value).__name__}.") from None
    return value


def is_true(value: Any, condition: str) -> bool:
    """A condition has to be true or false. Python would take any text for true."""
    if not isinstance(value, bool):
        raise StepFailed(f"{condition} gave {type(value).__name__}, not true or false.")
    return value


def plain_json(value: Any) -> Any:
    """A copy of a value as JSON has it: lists for tuples, a mark for half a character.

    What JSON cannot say, such as ``NaN``, is an error.
    """
    return json.loads(whole(json.dumps(value, ensure_ascii=False, allow_nan=False)))


def whole(text: str) -> str:
    """The text with a mark for half a character, which no file or request can hold."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def as_text(value: Any) -> str:
    """How a value is shown to a model: text as it is, everything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def key_from(variable: str) -> str:
    """A key from an environment variable. Keys never belong in a file."""
    key = os.environ.get(variable, "").strip()
    if not key:
        raise StepFailed(f"The environment variable {variable} is not set. It has to hold the key.")
    if not key.isascii() or not key.isprintable() or " " in key:  # an error would show the key
        raise StepFailed(f"What the environment variable {variable} holds is not a key.")
    return key


def no_extra_headers(host: str, *variables: str) -> None:
    """The SDK adds what these environment variables hold to every request, also to ``host``."""
    if found := [variable for variable in variables if os.environ.get(variable)]:
        raise StepFailed(f"Unset {', '.join(found)}: the SDK would send what it holds to {host}.")


async def answered(request: Awaitable[Any]) -> Any:
    """The response of a model. An error is told without its text, which can repeat the request."""
    try:
        return await request
    except Exception as error:
        status = getattr(error, "status_code", None) or getattr(error, "code", None)
        kind = f"{type(error).__name__}, {status}" if status else type(error).__name__
        raise StepFailed(f"The model did not answer ({kind}).", again=may_pass(error)) from error


def warn_of_half(whose: str, why: str = "was cut off at its length limit") -> None:
    """Half a text is still of use, so the run goes on with it."""
    print(f"Warning: The answer of {whose} {why}. The run goes on with it.", file=sys.stderr)


# ---------------------------------------------------------------- answers in a fixed form

_FENCE = re.compile(r"^```[a-zA-Z]*[^\S\n]*\n(.*)\n```$", re.DOTALL)
_IS_KIND: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: (
        (isinstance(v, int) and not isinstance(v, bool))
        or (isinstance(v, float) and v.is_integer())
    ),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def read_answer(
    text: str, schema: dict[str, Any], *, cut_off: bool = False
) -> tuple[Any, list[str]]:
    """The JSON in a model's answer, and what is wrong with it (nothing, if it fits)."""
    value, wrong = _read(text.strip(), schema)
    if wrong and cut_off:
        return None, ["it was cut off at the length limit: keep it shorter"]
    return value, wrong


def _read(text: str, schema: dict[str, Any]) -> tuple[Any, list[str]]:
    if fenced := _FENCE.match(text):
        text = fenced[1].strip()
    try:
        value = plain_json(json.loads(text))
    except json.JSONDecodeError as error:
        return None, [f"the reply is not valid JSON ({error.msg} at character {error.pos})"]
    except ValueError as error:
        return None, [f"the reply is not plain JSON data ({error})"]
    except RecursionError:
        return None, ["the reply is nested too deeply to read"]
    wrong = problems(value, schema)
    return (value if wrong else complete(value, schema)), wrong


def fitting(value: Any, schema: dict[str, Any], what: str) -> Any:
    """``value`` with its defaults filled in, or an error if it does not fit the schema."""
    if wrong := problems(value, schema):
        listing = "; ".join(wrong[:3]).replace("the reply", "it")
        raise StepFailed(f"{what} does not fit its schema: {listing}.")
    return complete(value, schema)


def with_defaults(value: Any, schema: dict[str, Any] | None) -> Any:
    """What an agent is given, with the defaults for what was left out."""
    if schema is None or problems(value, schema):
        return value
    return complete(value, schema, nulls=False)


def problems(value: Any, schema: dict[str, Any], path: str = "the reply") -> list[str]:
    """Every way a value differs from a JSON schema, ten at most."""
    kind = schema.get("type")
    if isinstance(kind, str) and not _IS_KIND[kind](value):  # a list of kinds: see the enum
        return [f"{path} should be {kind}, got {_kind_of(value)}"]
    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        options = ", ".join(json.dumps(option) for option in schema["enum"])
        return [f"{path} should be one of {options}, got {json.dumps(value)[:60]}"]
    found: list[str] = []
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            if item is not None or not schema["items"].get("nullable"):
                found += problems(item, schema["items"], f"{path}[{index}]")
    if isinstance(value, dict) and "properties" in schema:
        for name, inner in schema["properties"].items():
            where = name if path == "the reply" else f"{path}.{name}"
            optional = name not in schema.get("required", ())
            if name not in value:
                if not optional and inner.get("default") is None:
                    found.append(f"{where} is missing")
            elif value[name] is not None or not optional:
                found += problems(value[name], inner, where)
        if extra := sorted(set(value) - set(schema["properties"])):
            found.append(f"unexpected field(s): {', '.join(extra[:5])}")
    return found[:10]


def _same(value: Any, option: Any) -> bool:
    """Python takes ``True`` for 1. JSON does not."""
    return bool(value == option) and isinstance(value, bool) is isinstance(option, bool)


def _kind_of(value: Any) -> str:
    if value is None:
        return "null"
    names = {"boolean": "a boolean", "number": "a number", "string": "a string", "array": "a list"}
    return next((name for kind, name in names.items() if _IS_KIND[kind](value)), "an object")


def complete(value: Any, schema: dict[str, Any], *, nulls: bool = True) -> Any:
    """A value that fits, with every field of its schema in it: a default, or ``None``.

    Without ``nulls``, a field that was left out and has no default stays out.
    """
    if isinstance(value, dict) and "properties" in schema:
        filled = {name: item for name, item in value.items() if name not in schema["properties"]}
        for name, inner in schema["properties"].items():
            optional = name not in schema.get("required", ())
            default = inner.get("default")
            if name in value and not (value[name] is None and optional):
                filled[name] = complete(value[name], inner, nulls=nulls)
            elif default is not None or (optional and (nulls or name in value)):
                filled[name] = complete(copy.deepcopy(default), inner, nulls=nulls)
        return filled
    if isinstance(value, list) and "items" in schema:
        inner = schema["items"]
        items = [inner.get("default") if item is None else item for item in value]
        return [complete(item, inner, nulls=nulls) for item in items]
    if isinstance(value, float) and schema.get("type") == "integer":
        return int(value)  # 3.0 is a whole number in JSON
    return value
