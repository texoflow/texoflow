"""Writing Python source: texts as literals, and expressions laid out the way ``ruff`` does.

Everything a workflow says (prompts, names, descriptions, web addresses) comes into an exported
file through ``quoted``, ``block_text``, ``comment`` or a checked identifier. Nothing else may
put its text there: that is what keeps a hostile workflow file from becoming code.
"""

from __future__ import annotations

import builtins
import keyword
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from texoflow.security.hidden import is_hidden

WIDTH = 100
INDENT = "    "


# ---------------------------------------------------------------- texts


def _escaped(character: str) -> str:
    """One character as it may stand in a literal. What cannot be seen is written as a code."""
    named = {"\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r"}
    if character in named:
        return named[character]
    if character.isprintable() and not is_hidden(character):
        return character
    code = ord(character)
    if code <= 0xFF:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


def quoted(text: str) -> str:
    """``text`` as a Python literal on one line."""
    quote = "'" if text.count('"') > text.count("'") else '"'
    return quote + "".join(f"\\{c}" if c == quote else _escaped(c) for c in text) + quote


def block_text(text: str) -> str:
    """``text`` as a literal over several lines, easy to read and to edit."""
    lines = []
    for line in text.split("\n"):
        written = "".join("\t" if c == "\t" else _escaped(c) for c in line)
        if written.endswith((" ", "\t")):  # editors remove blanks at the end of a line
            written = f"{written[:-1]}\\x{ord(written[-1]):02x}"
        lines.append(written)
    inside = _never_ending("\n".join(lines), at_end=True)
    return f'"""\\\n{inside}"""'


def _never_ending(text: str, *, at_end: bool) -> str:
    """``text``, whose backslashes are escaped already, without quotes that would end it.

    ``at_end``: whether the closing quotes follow at once.
    """
    return re.sub(r'"(?="")|"\Z' if at_end else r'"(?="")', r"\\\g<0>", text)


def comment(text: str, indent: str = "") -> list[str]:
    """``text`` as comment lines. Line ends and hidden characters in it are only characters."""
    return [f"{indent}# {line}" for line in wrapped(one_line(text), WIDTH - len(indent) - 2)]


def one_line(text: str) -> str:
    """``text`` with every run of blanks as one space, and hidden characters as codes."""
    return "".join(_escaped(c) if c != "\\" else c for c in " ".join(text.split()))


def docstring(paragraphs: Iterable[str], indent: str = "") -> list[str]:
    """Lines of a docstring. Only a backslash or a quote could end it early: neither can."""
    lines = [line.replace("\\", "\\\\") for line in paragraphs]
    if len(lines) == 1 and len(indent) + len(lines[0]) + 6 <= WIDTH:
        return [f'{indent}"""{_never_ending(lines[0], at_end=True)}"""']
    text = [_never_ending(line, at_end=False) for line in lines]
    return [
        f'{indent}"""{text[0]}',
        *(f"{indent}{line}" if line else "" for line in text[1:]),
        f'{indent}"""',
    ]


def wrapped(text: str, width: int) -> list[str]:
    """``text`` broken at spaces into lines of at most ``width`` characters where possible."""
    lines = [""]
    for word in text.split(" "):
        if lines[-1] and len(lines[-1]) + 1 + len(word) > width:
            lines.append(word)
        else:
            lines[-1] = f"{lines[-1]} {word}" if lines[-1] else word
    return lines


# ---------------------------------------------------------------- expressions


@dataclass(frozen=True)
class Code:
    """An expression that is written as it is."""

    text: str


@dataclass(frozen=True)
class Text:
    """A text literal. A long one becomes several pieces in brackets."""

    value: str


@dataclass(frozen=True)
class Group:
    """Parts in brackets: a call, a list, a dictionary. Written over several lines if needed."""

    opening: str
    parts: tuple[tuple[str, Expression], ...]
    """What stands before each value (``name=`` or ``"key": ``), and the value."""
    closing: str


@dataclass(frozen=True)
class Before:
    """Something in front of an expression: ``await``, ``lambda:``."""

    prefix: str
    inner: Expression


Expression = Code | Text | Group | Before


def call(function: str, *arguments: Expression, **named: Expression | None) -> Group:
    """``function(...)``. Named arguments that are None are left out."""
    parts = [("", argument) for argument in arguments]
    parts += [(f"{name}=", value) for name, value in named.items() if value is not None]
    return Group(f"{function}(", tuple(parts), ")")


def mapping(items: Iterable[tuple[str, Expression]]) -> Expression:
    """A dictionary with text keys."""
    return Group("{", tuple((f"{quoted(key)}: ", value) for key, value in items), "}")


def listing(items: Iterable[Expression]) -> Expression:
    """A list."""
    return Group("[", tuple(("", item) for item in items), "]")


def literal(value: Any) -> Expression:
    """Plain data (what YAML and JSON can hold) as Python."""
    if isinstance(value, str):
        return Text(value)
    if isinstance(value, dict):
        return mapping((str(key), literal(item)) for key, item in value.items())
    if isinstance(value, list | tuple):
        return listing(literal(item) for item in value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Infinite numbers and NaN are not plain data.")
    if value is None or isinstance(value, bool | int | float):
        return Code(repr(value))
    raise TypeError(f"{type(value).__name__} is not plain data.")


def flat(expression: Expression) -> str:
    """An expression on one line."""
    if isinstance(expression, Code):
        return expression.text
    if isinstance(expression, Text):
        return quoted(expression.value)
    if isinstance(expression, Before):
        return expression.prefix + flat(expression.inner)
    inside = ", ".join(prefix + flat(value) for prefix, value in expression.parts)
    return f"{expression.opening}{inside}{expression.closing}"


def lay_out(expression: Expression, *, indent: str = "", before: str = "", after: str = "") -> str:
    """``before`` + the expression + ``after``, broken into lines where it is too long."""
    line = before + flat(expression) + after
    if len(indent) + len(line) <= WIDTH and "\n" not in line:
        return indent + line
    if isinstance(expression, Before):
        return lay_out(
            expression.inner, indent=indent, before=before + expression.prefix, after=after
        )
    deeper = indent + INDENT
    if isinstance(expression, Text) and " " in expression.value:
        pieces = [quoted(piece) for piece in _pieces(expression.value, WIDTH - len(deeper))]
        body = "\n".join(deeper + piece for piece in pieces)
        return f"{indent}{before}(\n{body}\n{indent}){after}"
    if isinstance(expression, Group) and expression.parts:
        body = "\n".join(
            lay_out(value, indent=deeper, before=prefix, after=",")
            for prefix, value in expression.parts
        )
        return f"{indent}{before}{expression.opening}\n{body}\n{indent}{expression.closing}{after}"
    return indent + line


def _pieces(text: str, width: int) -> list[str]:
    """A long text cut after spaces, so that each piece fits as a literal."""
    pieces = [""]
    for word in re.findall(r"\S*\s*", text):
        if pieces[-1] and len(quoted(pieces[-1] + word)) > width:
            pieces.append(word)
        else:
            pieces[-1] += word
    return pieces


# ---------------------------------------------------------------- names


_NOT_USED_IN_RUN = frozenset(
    {"filter", "format", "hash", "help", "id", "input", "license", "map", "max", "min", "next",
     "object", "open", "sum", "type"}
)  # fmt: skip
"""Python's functions that people like to name an input after, and that no ``run()`` calls."""


class Names:
    """Gives every step, input and constant a Python name of its own."""

    def __init__(self, taken: Iterable[str]) -> None:
        self.taken = {*taken, *dir(builtins), *keyword.kwlist, *keyword.softkwlist}

    def new(self, wish: str, *others: str) -> str:
        """``wish`` if it is free, else one of ``others``, else ``wish`` with a number."""
        clean = [_identifier(name) for name in (wish, *others)]
        numbered = (f"{clean[0]}_{number}" for number in range(2, 1_000_000))
        name = next(n for options in (clean, numbered) for n in options if n not in self.taken)
        self.taken.add(name)
        return name

    def argument(self, wish: str) -> str:
        """A name for an input of ``run()``. There it may hide a function of Python's own."""
        return wish if wish in _NOT_USED_IN_RUN else self.new(wish)


def _identifier(text: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_") or "value"
    return f"n_{name}" if name[0].isdigit() else name
