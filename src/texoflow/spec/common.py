"""Building blocks shared by flow and agent files: ids, references, limits, permissions."""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

MAX_ID_LENGTH = 64
RESERVED_NAMES = frozenset({"inputs", "item", "loop", "true", "false", "null", "none"})
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_REF_RE = re.compile(r"^\$([A-Za-z][A-Za-z0-9_]*)((?:\.[A-Za-z0-9_]+)*)$")


class SpecModel(BaseModel):
    """Base for every file model: unknown keys are errors, never silently ignored."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        validate_assignment=True,
        str_strip_whitespace=False,
    )


def check_identifier(value: str, what: str = "id") -> str:
    """Validate a node, agent, input or field name."""
    if not _ID_RE.match(value):
        raise ValueError(
            f"{what} '{value}' must start with a letter and use only letters, digits and '_'"
        )
    if len(value) > MAX_ID_LENGTH:
        raise ValueError(f"{what} '{value}' is longer than {MAX_ID_LENGTH} characters")
    if keyword.iskeyword(value) or value.lower() in RESERVED_NAMES:
        raise ValueError(f"{what} '{value}' is a reserved word; choose another name")
    return value


Identifier = Annotated[str, AfterValidator(check_identifier)]


@dataclass(frozen=True)
class Ref:
    """A parsed value reference such as ``$classify.category``."""

    root: str
    path: tuple[str, ...] = ()

    def __str__(self) -> str:
        return "$" + ".".join((self.root, *self.path))


def parse_ref(value: str) -> Ref | None:
    """Return the reference in ``value``, or None if it is a literal.

    ``$$text`` is the escape for a literal string starting with ``$``.
    Raises ValueError for strings that start with ``$`` but are not valid references.
    """
    if not value.startswith("$") or value.startswith("$$"):
        return None
    match = _REF_RE.match(value)
    if match is None:
        raise ValueError(
            f"'{value}' is not a valid reference; use $inputs.<name> or $<node>.<field> "
            "(write $$ for a literal dollar sign)"
        )
    root, rest = match.group(1), match.group(2)
    return Ref(root=root, path=tuple(p for p in rest.split(".") if p))


def iter_refs(value: Any) -> list[Ref]:
    """Every reference inside a (possibly nested) input value."""
    found: list[Ref] = []
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            ref = parse_ref(item)
            if ref is not None:
                found.append(ref)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def _check_value(value: Any) -> Any:
    iter_refs(value)  # raises ValueError on malformed references
    return value


# A node input: a single reference, a literal, or a mapping/list mixing both.
InputValue = Annotated[Any, AfterValidator(_check_value)]


class Limits(SpecModel):
    """Caps on a run, a node or an agent. A smaller number is always stricter."""

    max_steps: int | None = Field(default=None, ge=1, le=200)
    max_cost_usd: float | None = Field(default=None, ge=0)
    timeout_s: float | None = Field(default=None, gt=0, le=86_400)
    max_delegations: int | None = Field(default=None, ge=0, le=50)


class FilePermissions(SpecModel):
    """Project-relative paths or glob patterns a node may read or write."""

    read: list[str] = Field(default_factory=list)
    write: list[str] = Field(default_factory=list)


class Permissions(SpecModel):
    """What a flow, node or agent may reach. Anything not listed is blocked at run time."""

    network: list[str] = Field(default_factory=list)
    files: FilePermissions = Field(default_factory=FilePermissions)
    secrets: list[str] = Field(default_factory=list)


class Retry(SpecModel):
    """Retries with exponential backoff for one node."""

    attempts: int = Field(default=1, ge=1, le=10)
    backoff_s: float = Field(default=1.0, ge=0, le=300)
