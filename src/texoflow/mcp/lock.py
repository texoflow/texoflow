"""``mcp.lock``: the definitions of the tools a project uses from MCP servers.

It is written by ``texo mcp trust``, after a person has read the definitions, and belongs in git
beside ``texo.toml``. Models are shown what stands here and never what a server says later; a
server whose tools differ is not used. Only tools named under ``[tools.*]`` are kept.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from texoflow.errors import Diagnostic, SpecError
from texoflow.security.hidden import hidden_in
from texoflow.security.redact import strings_in
from texoflow.spec.yamlio import atomic_write, read_text

LOCK_NAME = "mcp.lock"
MAX_DEFINITION_BYTES = 50_000
MAX_DEPTH = 20
TOOL_NAME = re.compile(r"[A-Za-z0-9_./-]{1,128}", re.ASCII)
_OPEN = ("allOf", "anyOf", "oneOf", "if", "patternProperties", "$ref", "$dynamicRef")
_REFERENCES = ("$ref", "$dynamicRef", "$recursiveRef")


@dataclass(frozen=True)
class Definition:
    """What a server says about one of its tools."""

    description: str = ""
    input_schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object"})
    output_schema: Mapping[str, Any] | None = None
    title: str = ""
    """For people. Neither this nor ``hints`` is compared or given to a model."""
    hints: Mapping[str, Any] | None = None
    """What the server claims about the tool (read-only, destructive...). Shown, never believed."""

    @property
    def compared(self) -> dict[str, Any]:
        """The part that must stay the same."""
        return {
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
        }

    @property
    def required(self) -> list[str]:
        """The names that must be given."""
        names = self.input_schema.get("required")
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []

    @property
    def names(self) -> list[str] | None:
        """The names the tool takes; None when the schema leaves it open.

        A schema that does not say whether others are allowed is read as "no": nearly always
        such a name is a mistake, and servers ignore it without a word.
        """
        schema = self.input_schema
        known = schema.get("properties")
        if schema.get("additionalProperties") or any(word in schema for word in _OPEN):
            return None
        if not isinstance(known, Mapping):
            return None
        return [str(name) for name in known]

    @property
    def data(self) -> dict[str, Any]:
        """As it is saved."""
        extra = {"title": self.title or None, "hints": self.hints or None}
        return {k: v for k, v in {**self.compared, **extra}.items() if v is not None}


@dataclass(frozen=True)
class Lock:
    """Definitions by server, then by the server's own name for the tool."""

    servers: Mapping[str, Mapping[str, Definition]] = field(default_factory=dict)


def problem_in(name: str, definition: Definition) -> str:
    """Why a definition cannot be used, or nothing.

    A model reads these texts as instructions, so a person must be able to see all of them.
    """
    if not TOOL_NAME.fullmatch(name):
        return "has a name with characters that tools may not have"
    try:
        text = json.dumps(definition.data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return "has a definition that is not plain JSON"
    if len(text.encode("utf-8", "replace")) > MAX_DEFINITION_BYTES:
        return f"has a definition of more than {MAX_DEFINITION_BYTES:,} bytes"
    if codes := hidden_in("\n".join(strings_in(definition.data))):
        return f"has characters in its definition that do not show on screen ({codes[0]})"
    return _problem_in_schemas(definition)


def _problem_in_schemas(definition: Definition) -> str:
    for what, schema in (("input", definition.input_schema), ("output", definition.output_schema)):
        if schema is None:
            continue
        if schema.get("type") != "object":
            return f"has an {what} schema that is not an object"
        if why := _schema_problem(schema):
            return f"has an {what} schema that {why}"
    return ""


def _schema_problem(schema: Mapping[str, Any]) -> str:
    stack: list[tuple[Any, int]] = [(schema, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_DEPTH:
            return f"is nested more than {MAX_DEPTH} levels deep"
        if isinstance(value, Mapping):
            for key in _REFERENCES:
                target = value.get(key)
                if isinstance(target, str) and not target.startswith("#"):
                    return "points to an address outside it"
            stack += [(inner, depth + 1) for inner in value.values()]
        elif isinstance(value, list):
            stack += [(inner, depth + 1) for inner in value]
    return ""


def read_lock(root: Path) -> Lock:
    """The project's lock; an empty one if there is no file."""
    path = root / LOCK_NAME
    if not path.exists():
        return Lock()
    try:
        data = json.loads(read_text(path))
        servers = {
            str(server): {str(tool): _definition(entry) for tool, entry in tools.items()}
            for server, tools in data["servers"].items()
        }
        newer = data["version"] != 1
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
        raise _broken(
            path, f"{LOCK_NAME} cannot be read: it is not what Texo Flow wrote."
        ) from None
    if newer:
        raise _broken(path, f"{LOCK_NAME} was written by a newer version of Texo Flow.")
    for server, tools in servers.items():
        for tool, definition in tools.items():
            if why := problem_in(tool, definition):
                raise _broken(path, f"{LOCK_NAME}: the tool '{server}:{tool}' {why}.")
    return Lock(servers)


def _definition(entry: Mapping[str, Any]) -> Definition:
    known = Definition(**entry)
    texts = (known.description, known.title)
    schemas = (known.input_schema, known.output_schema or {}, known.hints or {})
    if not all(isinstance(t, str) for t in texts) or not all(isinstance(s, dict) for s in schemas):
        raise TypeError
    return known


def _broken(path: Path, message: str) -> SpecError:
    return SpecError(
        [
            Diagnostic(
                message,
                "Take the file from git again, or delete it and run texo mcp trust for each of "
                "your servers.",
                file=path,
                code="mcp_lock",
            )
        ]
    )


def write_lock(root: Path, lock: Lock) -> None:
    """Save the lock, sorted, so that two people's files differ only where the tools do."""
    servers = {
        server: {tool: definition.data for tool, definition in sorted(tools.items())}
        for server, tools in sorted(lock.servers.items())
        if tools
    }
    text = json.dumps({"version": 1, "servers": servers}, indent=2, ensure_ascii=False)
    atomic_write(root / LOCK_NAME, text + "\n")


__all__ = ["LOCK_NAME", "Definition", "Lock", "problem_in", "read_lock", "write_lock"]
