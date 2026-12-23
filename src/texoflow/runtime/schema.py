"""Output schemas at run time: JSON Schema for providers, and checking what a model returned."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from texoflow.errors import RunError
from texoflow.runtime.values import ensure_json
from texoflow.security.redact import redact_value
from texoflow.spec.fields import FieldSpec, object_of

_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```\s*$", re.DOTALL)
MAX_PROBLEMS = 10


def json_schema(spec: FieldSpec) -> dict[str, Any]:
    """The JSON Schema for one field (what structured-output APIs expect)."""
    out: dict[str, Any] = {}
    kind = spec.kind
    if kind != "any":
        out["type"] = kind
    if spec.description:
        out["description"] = spec.description
    if spec.enum is not None:
        out["enum"] = list(spec.enum)
    if spec.items is not None:
        out["items"] = json_schema(spec.items)
    if spec.properties is not None:
        out["properties"] = {k: json_schema(v) for k, v in spec.properties.items()}
        out["required"] = [k for k, v in spec.properties.items() if v.required]
        out["additionalProperties"] = False
    return out


def object_schema(fields: Mapping[str, FieldSpec]) -> dict[str, Any]:
    return json_schema(object_of(dict(fields)))


def problems(value: Any, spec: FieldSpec, path: str = "") -> list[str]:
    """Every way ``value`` fails to match ``spec`` (empty when it matches), up to a limit."""
    found: list[str] = []
    _check(value, spec, path or "the reply", found)
    return found[:MAX_PROBLEMS]


_TYPE_CHECKS: dict[str, Any] = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def _check(value: Any, spec: FieldSpec, path: str, found: list[str]) -> None:
    if len(found) >= MAX_PROBLEMS:
        return
    kind = spec.kind
    if kind != "any" and not _TYPE_CHECKS[kind](value):
        found.append(f"{path} should be {kind}, got {_describe(value)}")
        return
    if spec.enum is not None and value not in spec.enum:
        options = ", ".join(json.dumps(v) for v in spec.enum)
        shown = json.dumps(redact_value(value))[:60]  # redact first: a cut hides a key
        found.append(f"{path} should be one of {options}, got {shown}")
        return
    if isinstance(value, list) and spec.items is not None:
        for index, item in enumerate(value):
            _check(item, spec.items, f"{path}[{index}]", found)
    if isinstance(value, dict) and spec.properties is not None:
        for name, field_spec in spec.properties.items():
            where = f"{path}.{name}" if path != "the reply" else name
            if name not in value:
                if field_spec.required and field_spec.default is None:
                    found.append(f"{where} is missing")
                continue
            _check(value[name], field_spec, where, found)
        extra = sorted(set(value) - set(spec.properties))
        if extra:
            found.append(f"unexpected field(s): {', '.join(extra[:5])}")


def _describe(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "a list"
    return "an object"


def with_defaults(value: Any, spec: FieldSpec) -> Any:
    """Fill in declared defaults for missing optional fields."""
    if isinstance(value, dict) and spec.properties is not None:
        filled = dict(value)
        for name, field_spec in spec.properties.items():
            if name not in filled and field_spec.default is not None:
                filled[name] = field_spec.default
        return filled
    return value


def parse_json_reply(text: str) -> Any:
    """Read the JSON in a model reply (a bare object, or one wrapped in a ``` fence).

    Raises ValueError with a short reason when there is no valid JSON.
    """
    stripped = text.strip()
    fenced = _FENCE_RE.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()
    try:
        return ensure_json(json.loads(stripped), "the reply", outside=True)
    except json.JSONDecodeError as exc:
        reason = f"the reply is not valid JSON ({exc.msg} at character {exc.pos})"
        raise ValueError(reason) from None
    except RecursionError:
        raise ValueError("the reply is nested too deeply to read") from None
    except RunError as exc:
        raise ValueError(exc.message.rstrip(".")) from None
