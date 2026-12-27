"""Output schemas at run time: JSON Schema for providers, and checking what a model returned."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from texoflow.errors import RunError
from texoflow.runtime.values import copy_json, ensure_json
from texoflow.security.redact import redact_value
from texoflow.spec.fields import FieldSpec, object_of

# Never two repeats that can match the same text: a model's reply could then take minutes to read.
_FENCE_RE = re.compile(r"^```[a-zA-Z]*[^\S\n]*\n(.*)\n```$", re.DOTALL)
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
        if kind == "any" and spec.type is None and len(spec.enum) > 1:
            kinds = [FieldSpec(enum=[v]).kind if v is not None else "null" for v in spec.enum]
            out["type"] = list(dict.fromkeys(kinds))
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
    "integer": lambda v: (
        (isinstance(v, int) and not isinstance(v, bool))
        or (isinstance(v, float) and v.is_integer())
    ),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def _check(value: Any, spec: FieldSpec, path: str, found: list[str]) -> None:
    """Add to ``found`` every way in which ``value`` does not fit."""
    if len(found) >= MAX_PROBLEMS:
        return
    if value is None and not spec.required:
        return  # the same as leaving it out
    kind = spec.kind
    if kind != "any" and not _TYPE_CHECKS[kind](value):
        found.append(f"{path} should be {kind}, got {_describe(value)}")
        return
    # In Python True == 1, which an enum with both kinds of value would let through.
    if spec.enum is not None and not any(
        value == v and isinstance(value, bool) is isinstance(v, bool) for v in spec.enum
    ):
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
    """What a value is, in the words of JSON. Never the value itself: it could be private."""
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


def with_defaults(value: Any, spec: FieldSpec, *, nulls: bool = True) -> Any:
    """A checked value with every declared field in it, at any depth.

    A field that was left out gets its default. An optional one without a default gets null, so a
    later step can always read it; without ``nulls`` it stays out.
    """
    if value is None and not spec.required:
        value = copy_json(spec.default)
    if isinstance(value, dict) and spec.properties is not None:
        filled = {k: v for k, v in value.items() if k not in spec.properties}
        for name, field_spec in spec.properties.items():
            if name in value:
                filled[name] = with_defaults(value[name], field_spec, nulls=nulls)
            elif field_spec.default is not None or (nulls and not field_spec.required):
                filled[name] = with_defaults(copy_json(field_spec.default), field_spec, nulls=nulls)
        return filled
    if isinstance(value, list) and spec.items is not None:
        return [with_defaults(item, spec.items, nulls=nulls) for item in value]
    if spec.kind == "integer" and isinstance(value, float):
        return int(value)  # 3.0 is a whole number in JSON
    return value


def input_with_defaults(value: Any, fields: Mapping[str, FieldSpec] | None, whose: str) -> Any:
    """What a tool or an agent is given, with the defaults of its ``input_schema``.

    A default comes from the project's own files, but has to fit like any other value. An input
    that does not fit is returned as it is: finding that is up to the caller.
    """
    if not fields or not isinstance(value, Mapping):
        return value
    spec = object_of(dict(fields))
    if problems(value, spec):
        return value
    filled = with_defaults(value, spec, nulls=False)
    found = problems(filled, spec)
    if found:
        raise RunError(
            f"A default in the input_schema of {whose} does not fit: {'; '.join(found[:3])}.",
            "Change the default, or the type of that field.",
            code="bad_default",
        )
    return filled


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
