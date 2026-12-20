"""Terminal output: the SPEC palette through a Rich theme, plain text when piped or NO_COLOR.

Colour always comes with a word ("error", "ok", "blocked"), never alone, so plain output loses
nothing. Tables become two-space aligned columns when the output is not a terminal, so they
stay easy to read in logs and easy to parse with ``cut`` or ``awk``.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rich.console import Console

    from texoflow.errors import Diagnostic

# Mid-tones of the SPEC palette: readable on both light and dark terminal backgrounds.
THEME = {
    "accent": "#6B82E0",  # indigo
    "running": "#C98A00",  # saffron
    "error": "bold #D0505A",  # madder
    "blocked": "bold #D0505A",
    "warning": "#C98A00",
    "ok": "#5A9A4C",  # weld
    "muted": "#8A93A5",  # ink-muted
    "name": "bold",
}


def plain() -> bool:
    """True when colour and layout should be off: NO_COLOR is set or stdout is not a terminal."""
    if os.environ.get("NO_COLOR"):
        return True
    stream = sys.stdout
    return not (hasattr(stream, "isatty") and stream.isatty())


def console(*, stderr: bool = False) -> Console:
    """A console for this moment's stdout or stderr (tests swap the streams)."""
    from rich.console import Console  # noqa: PLC0415 - Rich loads only when output is printed
    from rich.theme import Theme  # noqa: PLC0415

    is_plain = plain()
    return Console(
        file=sys.stderr if stderr else sys.stdout,
        theme=Theme(THEME),
        no_color=is_plain,
        highlight=False,
        emoji=False,
        soft_wrap=is_plain,
        force_terminal=not is_plain,  # plain() already looked at the stream
    )


_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    """``text`` without terminal control codes or text-direction overrides.

    Model output shown in a terminal could otherwise hide or rewrite what a person reads,
    for example the value they are asked to approve.
    """
    return _CONTROL.sub("\N{REPLACEMENT CHARACTER}", text)


def escape(text: object) -> str:
    """Text shown as-is: no Rich markup, no terminal control codes."""
    from rich.markup import escape as rich_escape  # noqa: PLC0415

    return rich_escape(clean(str(text)))


def say(text: str = "", *, style: str | None = None, stderr: bool = False) -> None:
    """Print one line; ``text`` may use theme markup such as ``[ok]ok[/ok]``."""
    console(stderr=stderr).print(text, style=style)


def status(word: str, style: str, text: str, *, stderr: bool = False) -> None:
    """A status word followed by plain text: ``ok  3 workflows checked``."""
    say(f"[{style}]{escape(word)}[/{style}]  {text}", stderr=stderr)


def diagnostic(d: Diagnostic, *, stderr: bool = False) -> None:
    """One problem, worded exactly as everywhere else (``Diagnostic.render``)."""
    style = "error" if d.severity == "error" else "warning"
    first, _, rest = d.render().partition("\n")
    label = f"{d.severity}:"
    head = escape(first)
    if label in first:
        head = head.replace(label, f"[{style}]{label}[/{style}]", 1)
    say(head, stderr=stderr)
    if rest:
        say(f"[muted]{escape(rest)}[/muted]", stderr=stderr)


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    """Aligned columns; a Rich table on a terminal, two-space separated text otherwise."""
    if plain():
        cells = [[str(h) for h in headers], *[[str(c) for c in row] for row in rows]]
        widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
        for row in cells:
            say(escape("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip()))
        return
    from rich import box  # noqa: PLC0415
    from rich.table import Table  # noqa: PLC0415

    grid = Table(box=box.SIMPLE_HEAD, header_style="muted", pad_edge=False)
    for header in headers:
        grid.add_column(header)
    for values in rows:
        grid.add_row(*(escape(c) for c in values))
    console().print(grid)


__all__ = ["THEME", "console", "diagnostic", "escape", "plain", "say", "status", "table"]
