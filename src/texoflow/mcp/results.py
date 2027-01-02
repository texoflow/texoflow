"""What goes to a tool of an MCP server, and what comes back as plain data."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from texoflow.errors import AnsweredWithError, RunError
from texoflow.mcp.lock import Definition
from texoflow.runtime.values import ensure_json, whole_text
from texoflow.security.hidden import visible
from texoflow.security.redact import redact_value

MAX_RESULT_CHARS = 1_000_000
SHOWN_ERROR_CHARS = 500


def checked_arguments(
    tool: str, definition: Definition, arguments: Any, node: str | None
) -> dict[str, Any]:
    """The arguments a server is sent. Names are checked here, everything else by the server."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise RunError(
            f"Tool '{tool}' takes named values.",
            "Write its input as names with values, like input: {path: $inputs.path}.",
            node=node,
            code="bad_input",
        )
    required, known = definition.required, definition.names
    given = {
        str(name): value
        for name, value in arguments.items()
        # Models write null for what they leave out.
        if value is not None or name in required
    }
    missing = [name for name in required if name not in given]
    unknown = [name for name in given if known is not None and name not in known]
    if missing or unknown:
        what = f"needs '{missing[0]}'" if missing else f"does not take '{unknown[0]}'"
        names = ", ".join(known or required) or "nothing"
        raise RunError(f"Tool '{tool}' {what}.", f"It takes: {names}.", node=node, code="bad_input")
    return given


def plain_result(tool: str, result: Any, node: str | None) -> dict[str, Any]:
    """``{text, data}`` from the SDK's result, or the server's error as an exception."""
    text = whole_text("\n".join(_texts(result.content or [])))
    if len(text) > MAX_RESULT_CHARS:
        raise RunError(
            f"Tool '{tool}' sent more than {MAX_RESULT_CHARS:,} characters.",
            "Ask it for less at once.",
            node=node,
            code="tool_result",
        )
    if result.is_error:
        raise answered_with_error(tool, text, node)
    data = ensure_json(result.structured_content, f"Tool '{tool}' result", outside=True)
    found: dict[str, Any] = redact_value({"text": text, "data": data})
    return found


def answered_with_error(
    tool: str, text: str, node: str | None, *, retryable: bool = True
) -> AnsweredWithError:
    """The server's own words as an error: one line for the person, all of it for a model."""
    answer = str(redact_value(text))
    # On lines of its own, the text could pass for something that Texo Flow says.
    line = " ".join(visible(answer[: SHOWN_ERROR_CHARS + 1]).split())
    short = line if len(answer) <= SHOWN_ERROR_CHARS else f"{line}..."
    return AnsweredWithError(
        f"Tool '{tool}' answered with an error: {short or 'it did not say which'}",
        "Check the tool's input. The text is the server's own.",
        node=node,
        answer=answer,
        retryable=retryable,
    )


def _texts(content: Any) -> list[str]:
    """Text as it is; a short note for everything a step cannot use."""
    found = []
    for part in content:
        kind = getattr(part, "type", "")
        if kind == "text":
            found.append(part.text)
        elif kind == "resource" and isinstance(getattr(part.resource, "text", None), str):
            found.append(part.resource.text)
        elif kind == "resource_link":
            found.append(f"[link to {str(part.uri)[:500]}]")
        else:
            found.append(f"[{kind if kind in {'image', 'audio'} else 'file'} left out]")
    return found


__all__ = ["answered_with_error", "checked_arguments", "plain_result"]
