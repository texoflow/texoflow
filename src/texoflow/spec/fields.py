"""Field types for inputs, outputs and output schemas.

A small, JSON-Schema-like vocabulary that people can write by hand::

    category: {enum: [billing, bug, other]}
    urgent: {type: boolean}
    sources: {type: array, items: {type: string}}
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, NamedTuple

from pydantic import Field, model_validator

from texoflow.spec.common import SpecModel

FieldType = Literal["string", "number", "integer", "boolean", "array", "object", "any"]
Scalar = str | int | float | bool | None


class FieldSpec(SpecModel):
    """The type of one value. ``type`` is inferred from ``enum``, ``items`` or ``properties``."""

    type: FieldType | None = None
    description: str | None = None
    enum: list[Scalar] | None = Field(default=None, min_length=1)
    items: FieldSpec | None = None
    properties: dict[str, FieldSpec] | None = None
    required: bool = True
    default: Any = None
    trust: Literal["trusted", "untrusted"] | None = None
    sensitivity: Literal["public", "private"] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> FieldSpec:
        if self.items is not None and self.kind not in {"array", "any"}:
            raise ValueError("'items' is only allowed on arrays; remove it, or set type: array")
        if self.properties is not None and self.kind not in {"object", "any"}:
            raise ValueError(
                "'properties' is only allowed on objects; remove it, or set type: object"
            )
        return self

    @property
    def kind(self) -> FieldType:
        """The declared or inferred type."""
        if self.type is not None:
            return self.type
        if self.enum is not None:
            return _scalar_kind(self.enum[0])
        if self.items is not None:
            return "array"
        if self.properties is not None:
            return "object"
        return "any"

    def lookup(self, path: tuple[str, ...]) -> FieldSpec | None:
        """The type at ``path`` below this field; None means unknown (``any``).

        Raises KeyError naming the missing field when the type is known and has no such field.
        """
        current: FieldSpec = self
        for part in path:
            kind = current.kind
            if kind == "any":
                return None
            if kind == "array" and part.isdigit():
                if current.items is None:
                    return None
                current = current.items
                continue
            if kind != "object" or current.properties is None:
                raise KeyError(part)
            if part not in current.properties:
                raise KeyError(part)
            current = current.properties[part]
        return current

    def inside(self, part: str) -> FieldSpec | None:
        """The declared type one step in (a property or a list item); None when not declared."""
        if self.kind == "array":
            return self.items if part.isdigit() else None
        if self.kind == "object" and self.properties is not None:
            return self.properties.get(part)
        return None


class OutputSpec(FieldSpec):
    """A flow output: a field type plus where its value comes from."""

    source: str | None = Field(default=None, alias="from")


def _scalar_kind(value: Scalar) -> FieldType:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "any"


def object_of(fields: dict[str, FieldSpec]) -> FieldSpec:
    """An object type with the given properties."""
    return FieldSpec(type="object", properties=fields)


TEXT_OUTPUT = object_of({"text": FieldSpec(type="string")})
"""Output type of an agent or llm node that declares no ``output_schema``."""


class Labels(NamedTuple):
    """Names of the fields labelled ``trust: untrusted`` and ``sensitivity: private``."""

    untrusted: frozenset[str] = frozenset()
    private: frozenset[str] = frozenset()


def field_labels(fields: Mapping[str, FieldSpec] | None, path: tuple[str, ...] = ()) -> Labels:
    """Every label in ``fields``, however deep, by dotted name (``customer.notes``).

    With a ``path``, the labels on that one value: on the value itself, on anything inside it and
    on everything around it. List items have no name of their own, so they go by their list's.
    """
    fields = fields or {}
    found: list[tuple[str, FieldSpec]] = []
    below = list(fields.items())
    if path and path[0] in fields:
        name, spec = path[0], fields[path[0]]
        for part in path[1:]:
            inner = spec.inside(part)
            if inner is None:  # the type is not known from here on: keep every label below
                break
            found.append((name, spec))
            name = f"{name}.{part}" if spec.kind == "object" else name
            spec = inner
        below = [(name, spec)]
    while below:
        name, spec = below.pop()
        found.append((name, spec))
        below.extend((f"{name}.{key}", inner) for key, inner in (spec.properties or {}).items())
        if spec.items is not None:
            below.append((name, spec.items))
    return Labels(
        frozenset(name for name, spec in found if spec.trust == "untrusted"),
        frozenset(name for name, spec in found if spec.sensitivity == "private"),
    )


def compatible(produced: FieldSpec | None, expected: FieldSpec) -> bool:
    """Whether a value of type ``produced`` can be used where ``expected`` is declared."""
    if produced is None:
        return True
    have, want = produced.kind, expected.kind
    if "any" in (have, want):
        return True
    if have == want:
        if want == "array" and produced.items is not None and expected.items is not None:
            return compatible(produced.items, expected.items)
        return True
    return have == "integer" and want == "number"


def value_matches(value: Any, spec: FieldSpec) -> bool:
    """Whether a concrete value fits ``spec`` (used for defaults and run inputs)."""
    if value is None:
        return not spec.required
    if spec.enum is not None and value not in spec.enum:
        return False
    checks: dict[FieldType, Any] = {
        "string": lambda v: isinstance(v, str),
        "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
        "any": lambda v: True,
    }
    return bool(checks[spec.kind](value))
