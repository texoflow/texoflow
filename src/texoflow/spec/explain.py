"""Plain words for what is wrong in a file: where, what, and how to put it right.

Pydantic's own messages speak of dictionaries, tuples and validators, and its paths name them too.
No message repeats a value from the file, which could be a pasted key or password. Names (of steps,
fields and types) are repeated.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_core import ErrorDetails

from texoflow.errors import Diagnostic
from texoflow.spec.agent import AgentBody
from texoflow.spec.nodes import NODE_CLASSES

Words = Callable[[Mapping[str, Any]], tuple[str, str]]

_TEXT = ("must be text", "Write text, in quotes if it is a number or starts with a bracket.")
_NUMBER = ("must be a number", "Write a number, like 30 or 0.5.")
_WHOLE = ("must be a whole number", "Write a whole number, like 3.")
_YES_NO = ("must be true or false", "Write true or false, without quotes.")
_LIST = ("must be a list", "Write it like [a, b], or as one '- item' per line.")
_MAPPING = ("must hold names with values", "Write 'name: value' lines, indented under it.")

_SAME: dict[str, tuple[str, str]] = {
    "missing": ("is required", "Add it."),
    "extra_forbidden": ("is not a known setting", "Fix its name, or remove it."),
    "string_type": _TEXT,
    "float_type": _NUMBER,
    "float_parsing": _NUMBER,
    "finite_number": _NUMBER,
    "int_type": _WHOLE,
    "int_parsing": _WHOLE,
    "int_from_float": _WHOLE,
    "int_parsing_size": _WHOLE,
    "bool_type": _YES_NO,
    "bool_parsing": _YES_NO,
    "list_type": _LIST,
    "tuple_type": _LIST,
    "dict_type": _MAPPING,
    "mapping_type": _MAPPING,
    "model_type": _MAPPING,
    "model_attributes_type": _MAPPING,
}


def _bound(words: str, key: str) -> Words:
    of = "of " if words.startswith("at ") else ""
    return lambda ctx: (
        f"must be {words} {ctx[key]:g}",
        f"Use a number {of}{words} {ctx[key]:g}.",
    )


def _entries(count: int) -> str:
    return "1 entry" if count == 1 else f"{count} entries"


_WITH_CONTEXT: dict[str, Words] = {
    "greater_than": _bound("greater than", "gt"),
    "greater_than_equal": _bound("at least", "ge"),
    "less_than": _bound("less than", "lt"),
    "less_than_equal": _bound("at most", "le"),
    "literal_error": lambda c: (f"must be {c['expected']}", "Use one of these values."),
    "enum": lambda c: (f"must be {c['expected']}", "Use one of these values."),
    "too_short": lambda c: (
        f"needs at least {_entries(c['min_length'])}",
        "Add what is missing.",
    ),
    "too_long": lambda c: (
        f"may have at most {_entries(c['max_length'])}",
        "Remove some, or split the file into smaller ones.",
    ),
    "string_too_short": lambda c: (
        f"needs at least {c['min_length']} characters",
        "Write a longer text.",
    ),
    "string_too_long": lambda c: (
        f"may have at most {c['max_length']:,} characters",
        "Shorten it. A long prompt can live in its own file, like prompts/name.md.",
    ),
}


def explain(err: ErrorDetails, where: str) -> tuple[str, str]:
    """The message and the fix for one validation error at ``where``."""
    kind, context = err["type"], err.get("ctx") or {}
    known = _SAME.get(kind)
    if known is None and kind in _WITH_CONTEXT:
        known = _WITH_CONTEXT[kind](context)
    if known is not None:
        return f"{where} {known[0]}.", known[1]
    # Our own checks write "what is wrong; how to fix it".
    what, _, fix = err["msg"].removeprefix("Value error, ").partition("; ")
    fix = f"{fix[:1].upper()}{fix[1:]}".rstrip(".") + "." if fix else f"Change {where}."
    return f"{where}: {what}.", fix


MAX_EXPLAINED = 200
"""Finding a likely name for each unknown field takes time, and nobody reads 30,000 problems."""


def suggest(word: str, options: Iterable[str]) -> str:
    match = difflib.get_close_matches(word, [o for o in options if o != word], n=1, cutoff=0.6)
    return f" Did you mean '{match[0]}'?" if match else ""


@cache
def _vocabulary() -> tuple[str, ...]:
    """Every field name used in Texo Flow files, for "did you mean" suggestions."""
    from texoflow.spec import agent, common, fields, flow, nodes  # noqa: PLC0415

    words: set[str] = set()
    for module in (agent, common, fields, flow, nodes):
        for obj in vars(module).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel):
                words.update(_fields(obj))
    return tuple(sorted(words))


def _fields(model: type[BaseModel]) -> list[str]:
    return [info.alias or name for name, info in model.model_fields.items()]


def _follow(
    tree: Any, loc: tuple[int | str, ...], *, from_pydantic: bool = True
) -> tuple[int | None, list[str], Any]:
    """Walk ``loc`` through the tree: the best line, the path as written, the last container.

    Pydantic adds steps that are not in the file: a step's type, and the name of the variant it
    tried ("AgentBody"). They are left out.
    """
    line: int | None = None
    path: list[str] = []
    current, inside, typed = tree, tree, not from_pydantic
    for at, part in enumerate(loc):
        last = at == len(loc) - 1
        if isinstance(current, Mapping):
            inside = current
            if not typed and part in NODE_CLASSES and current.get("type") == part:
                typed = True  # the step's type; the next part may be a field of the same name
                continue
            if part in current:
                key_line = current.lc.key(part)[0] if hasattr(current, "lc") else None
                line = key_line + 1 if key_line is not None else line
                path.append(str(part))
                current, typed = current[part], not from_pydantic
            elif last and part != "[key]":
                path.append(str(part))
        elif isinstance(current, list) and isinstance(part, int) and part < len(current):
            line = current.lc.item(part)[0] + 1 if hasattr(current, "lc") else line
            path.append(str(part))
            current, typed = current[part], False
    return line, path, inside


def line_of(tree: Any, loc: tuple[int | str, ...]) -> int | None:
    """The line of the last part of ``loc`` that is in the file (``loc`` as written there)."""
    return _follow(tree, loc, from_pydantic=False)[0]


def diagnose(
    errors: list[ErrorDetails], tree: Any, file: Path | None, model: type[BaseModel]
) -> list[Diagnostic]:
    """Each problem once, in the words of the file; ``model`` is what the file should hold."""
    ours = [err for err in errors if not _other_variant(err, tree)]
    found = [_diagnostic(err, tree, file, model) for err in ours[:MAX_EXPLAINED]]
    if len(ours) > MAX_EXPLAINED:
        found.append(
            Diagnostic(
                f"Stopped after {MAX_EXPLAINED} problems.",
                "Fix these first, then check again.",
                file=file,
                code="too_many",
            )
        )
    return list(dict.fromkeys(found))


def _other_variant(err: ErrorDetails, tree: Any) -> bool:
    """An agent step holds an id or a whole agent: leave out what the other one would need."""
    labels = [str(part) for part in err["loc"]]
    as_id = any(label.startswith("function-after[check_identifier") for label in labels)
    if not as_id and "AgentBody" not in labels:
        return False
    current = tree
    for part in err["loc"]:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        if str(part) == "AgentBody" or str(part).startswith("function-after"):
            break
    return isinstance(current, Mapping) == as_id


def _diagnostic(
    err: ErrorDetails, tree: Any, file: Path | None, model: type[BaseModel]
) -> Diagnostic:
    line, path, inside = _follow(tree, tuple(err["loc"]))
    node = path[1] if len(path) > 1 and path[0] == "nodes" else None
    message, fix, code = _words(err, path, inside, model)
    return Diagnostic(message, fix, file=file, line=line, node=node, code=code)


def _words(  # noqa: PLR0911 - one return per kind of problem
    err: ErrorDetails, path: list[str], inside: Any, model: type[BaseModel]
) -> tuple[str, str, str]:
    """Message, fix and code for one error that pydantic found."""
    kind, where = err["type"], ".".join(path) or "The file"
    key = path[-1] if path else ""
    types = ", ".join(NODE_CLASSES)
    if kind == "missing" and isinstance(err["loc"][-1], int):  # the second end of an edge
        return f"{where} needs two steps.", "Write an edge like [first, second].", "missing"
    if path[:1] == ["edges"] and kind == "too_long" and len(path) == 2:
        fix = "Write one edge for each pair: [a, b] and [b, c]."
        return f"{where} joins more than two steps.", fix, kind
    if kind == "missing":
        parent = ".".join(path[:-1]) or "the top level"
        return f"'{key}' is required.", f"Add '{key}:' under {parent}.", "missing"
    if kind == "extra_forbidden":
        if len(path) == 1:
            fix = f"Remove it.{suggest(key, _fields(model))}"
        elif "AgentBody" in err["loc"][-2:]:
            fix = f"Remove it.{suggest(key, _fields(AgentBody))}"
        else:
            fix = _remove(key, path, inside)
        return f"Unknown field '{key}' at {where}.", fix, "unknown_field"
    if kind == "union_tag_invalid":
        tag = str((err.get("ctx") or {}).get("tag", ""))
        fix = f"Use one of: {types}.{suggest(tag, NODE_CLASSES)}"
        return f"Unknown node type '{tag}'.", fix, "unknown_node_type"
    if kind == "union_tag_not_found":
        return "Node has no 'type'.", f"Add 'type:' with one of: {types}.", "missing"
    if path == ["version"]:
        return "Unsupported file version.", "Use 'version: 1'.", "version"
    return *explain(err, where), kind


def _remove(key: str, path: list[str], inside: Any) -> str:
    """What to do about a field that does not belong: the likely name, and for a step all names."""
    kind = inside.get("type") if isinstance(inside, Mapping) else None
    if kind not in NODE_CLASSES or path[:1] != ["nodes"]:
        return f"Remove it.{suggest(key, _vocabulary())}"
    fields = _fields(NODE_CLASSES[kind])
    listed = ", ".join(f for f in fields if f != "type")
    return f"Remove it.{suggest(key, fields)} A step of type {kind} takes: {listed}."
