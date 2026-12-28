"""Resolve value references (``$inputs.x``, ``$node.field``, ``$item``, ``$loop...``) at run time.

Every value a node produces is plain JSON (checked by ``ensure_json``), so it can be stored in a
checkpoint and shown in the Studio without any custom types.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from texoflow.errors import RunError
from texoflow.spec.common import Ref, parse_ref

MAX_VALUE_BYTES = 10_000_000
"""Largest value one node may produce (as JSON): keeps checkpoints and the Studio responsive."""

_NO_ITEM = object()


@dataclass
class Scope:
    """What references can see while one node runs."""

    inputs: Mapping[str, Any]
    results: dict[str, Any] = field(default_factory=dict)
    """Outputs of nodes in this graph that have finished (None for skipped nodes)."""
    skipped: set[str] = field(default_factory=set)
    item: Any = _NO_ITEM
    loop: Mapping[str, Any] | None = None
    """Inside a loop: ``round``, ``input`` and ``last`` (the previous round's outputs)."""
    outer: Scope | None = None
    """The enclosing graph, for a loop body or a map step."""

    def child(
        self,
        *,
        item: Any = _NO_ITEM,
        loop: Mapping[str, Any] | None = None,
    ) -> Scope:
        """A scope for a nested graph that can still see this one."""
        return Scope(
            inputs=self.inputs,
            results={},
            item=self.item if item is _NO_ITEM else item,
            loop=self.loop if loop is None else loop,
            outer=self,
        )

    def root(self, name: str) -> Any:
        """The value of a reference root: ``inputs``, ``item``, ``loop`` or a node id."""
        if name == "inputs":
            return dict(self.inputs)
        if name == "item":
            if self.item is _NO_ITEM:
                raise RunError(
                    "$item is only available inside a map node's step.",
                    "Use $inputs.<name> or $<node>.<field> here.",
                    code="ref",
                )
            return self.item
        if name == "loop":
            if self.loop is None:
                raise RunError(
                    "$loop is only available inside a loop node.",
                    "Use $inputs.<name> or $<node>.<field> here.",
                    code="ref",
                )
            return self.loop
        scope: Scope | None = self
        while scope is not None:
            if name in scope.results:
                return scope.results[name]
            scope = scope.outer
        raise RunError(
            f"'{name}' has no result yet.",
            "Add an edge so that it runs before the node that uses it.",
            code="ref",
        )

    def has(self, name: str) -> bool:
        if name in {"inputs", "item", "loop"}:
            return True
        scope: Scope | None = self
        while scope is not None:
            if name in scope.results:
                return True
            scope = scope.outer
        return False


def _step(value: Any, part: str, ref: Ref) -> Any:
    """One step into a value, for the reference ``ref``."""
    if value is None:
        return None  # a skipped node (or an empty $loop.last) reads as null all the way down
    if isinstance(value, Mapping):
        if part not in value and part not in getattr(value, "may_lack", ()):
            fields = ", ".join(sorted(str(k) for k in value)[:20])
            raise RunError(
                f"{ref} has no field '{part}' at run time (it has: {fields or 'no fields'}).",
                "Declare an output_schema on the node that produces it, or fix the reference.",
                code="ref",
            )
        return value[part]
    if isinstance(value, list) and part.isdigit():
        index = int(part)
        if index >= len(value):
            raise RunError(
                f"{ref}: index {index} is past the end of a list of {len(value)} items.",
                "Check the list has enough items before reading this one.",
                code="ref",
            )
        return value[index]
    raise RunError(
        f"{ref}: cannot read '{part}' from a {type(value).__name__}.",
        "Fix the reference.",
        code="ref",
    )


def lookup(ref: Ref, scope: Scope) -> Any:
    """The value of one reference, as a copy.

    A template or a tool may change what it is given. That must never reach the saved result of
    another step: what a person approved would no longer be what is sent.
    """
    value = scope.root(ref.root)
    for part in ref.path:
        value = _step(value, part, ref)
    return copy_json(value)


def copy_json(value: Any) -> Any:
    """A copy of a plain JSON value (everything a step produces is one)."""
    if value is None or isinstance(value, str | int | float):  # most values: asked first
        return value
    if isinstance(value, dict | Mapping):
        return {key: copy_json(inner) for key, inner in value.items()}
    if isinstance(value, list | tuple):
        return [copy_json(inner) for inner in value]
    return value


def left_empty(value: Any, scope: Scope) -> frozenset[str]:
    """Fields that the step named by ``value`` could have given, such as the ``note`` of ``$ask``.

    One that is missing reads as null by name, but is not in the copy that ``resolve`` makes.
    """
    ref = parse_ref(value) if isinstance(value, str) and not value.startswith("$$") else None
    if ref is None or ref.path:
        return frozenset()
    fields: frozenset[str] = getattr(scope.root(ref.root), "may_lack", frozenset())
    return fields


def resolve(value: Any, scope: Scope) -> Any:
    """Replace every reference inside ``value`` with its run-time value."""
    if isinstance(value, str):
        if value.startswith("$$"):
            return value[1:]
        ref = parse_ref(value)
        return value if ref is None else lookup(ref, scope)
    if isinstance(value, Mapping):
        return {str(k): resolve(v, scope) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, scope) for v in value]
    return value


class ExprScope(Mapping[str, Any]):
    """Names an expression may use, looked up lazily (only what the expression reads)."""

    def __init__(self, scope: Scope) -> None:
        self._scope = scope

    def __getitem__(self, name: str) -> Any:
        if not self._scope.has(name):
            raise KeyError(name)
        return self._scope.root(name)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self._scope.has(name)

    def __iter__(self) -> Iterator[str]:  # pragma: no cover - expressions never iterate scopes
        return iter(())

    def __len__(self) -> int:  # pragma: no cover
        return 0


MAX_VALUE_DEPTH = 100


def deeper_than(value: Any, limit: int) -> bool:
    """Whether lists and objects in ``value`` nest more than ``limit`` levels (no recursion)."""
    level = [value] if isinstance(value, dict | list) else []
    for _ in range(limit):
        level = [
            child
            for item in level
            for child in (item.values() if isinstance(item, dict) else item)
            if isinstance(child, dict | list)
        ]
        if not level:
            return False
    return True


def whole_text(text: str) -> str:
    """``text`` with each half of a character (a lone surrogate) replaced by U+FFFD.

    A model or server can send one ("\\ud83d" in JSON). It is not text: it cannot be saved or sent.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def ensure_json(value: Any, what: str, *, outside: bool = False) -> Any:
    """A plain-JSON copy of ``value`` (tuples become lists), or a clear error.

    With ``outside`` (content from a model or server), half characters are replaced, not refused.
    """
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise RunError(
            f"{what} is not plain JSON data ({exc}).",
            "Use only dicts, lists, strings, numbers, booleans and None.",
            code="not_json",
        ) from None
    except RecursionError:
        raise _too_deep(what) from None
    if outside:
        text = whole_text(text)
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise RunError(
            f"{what} holds half of a character (a lone surrogate), which is not text.",
            "Decode the text with errors='replace', or remove that character.",
            code="not_json",
        ) from None
    if size > MAX_VALUE_BYTES:
        raise RunError(
            f"{what} is larger than {MAX_VALUE_BYTES // 1_000_000} MB.",
            "Use a smaller value, or save large data to a file and pass on its path.",
            code="too_large",
        )
    try:
        plain = json.loads(text)
    except RecursionError:
        raise _too_deep(what) from None
    if deeper_than(plain, MAX_VALUE_DEPTH):
        raise _too_deep(what)
    return plain


def _too_deep(what: str) -> RunError:
    return RunError(
        f"{what} is nested more than {MAX_VALUE_DEPTH} levels deep.",
        "Use a flatter value, or pass it on as text.",
        code="too_deep",
    )
