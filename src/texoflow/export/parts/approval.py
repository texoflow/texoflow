"""Parts for ``human_approval`` steps: nothing goes on until a person says yes."""

from __future__ import annotations

import copy
import inspect
import json
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from texoflow.security.hidden import exact

Approver = Callable[[str, Any], bool | Awaitable[bool]]


class Stopped(Exception):
    """A person said no, and that ends the run."""


async def is_approved(approver: Approver | None, message: str, value: Any) -> bool:
    """Whether a person approves ``value``. Only a plain ``True`` counts as a yes."""
    answer = (approver or ask_in_terminal)(message, copy.deepcopy(value))
    if inspect.isawaitable(answer):
        answer = await answer
    return answer is True


def ask_in_terminal(message: str, value: Any) -> bool:
    """Show the value and ask. Hidden characters are shown as codes, so nothing can hide."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    lines = [f"  | {line}" for line in exact(text).split("\n")]
    question = exact(" ".join(message.split()))
    shown = "\n".join(["", question, "", *lines, f"end of the value: {len(lines):,} lines", ""])
    print(f"{shown}\nApprove? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() in {"y", "yes"}
    except EOFError:  # nobody is there to ask
        return False
