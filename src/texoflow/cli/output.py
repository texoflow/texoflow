"""Terminal output: the Texo Flow palette through a Rich theme, plain text when piped or NO_COLOR.

Colour always comes with a word ("error", "ok", "blocked"), never alone, so plain output loses
nothing. Tables become two-space aligned columns when the output is not a terminal, so they
stay easy to read in logs and easy to parse with ``cut`` or ``awk``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rich.console import Console

    from texoflow.errors import Diagnostic

# Mid-tones of the Texo Flow palette: readable on both light and dark terminal backgrounds.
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
    return bool(os.environ.get("NO_COLOR")) or not _in_terminal()


def _in_terminal() -> bool:
    stream = sys.stdout
    return hasattr(stream, "isatty") and stream.isatty()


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


def clean(text: str) -> str:
    """``text`` with terminal control codes and hidden characters written as codes.

    Model output shown in a terminal could otherwise hide or rewrite what a person reads,
    for example the value they are asked to approve.
    """
    from texoflow.security.hidden import visible  # noqa: PLC0415

    return visible(text)


def escape(text: object) -> str:
    """Text shown as-is: no Rich markup, no terminal control codes."""
    from rich.markup import escape as rich_escape  # noqa: PLC0415

    return rich_escape(clean(str(text)))


def framed(value: str) -> str:
    """A value to approve, set apart from what Texo Flow itself says.

    Every line starts with a bar, also where a long line is broken, and a last line tells the size:
    text inside the value cannot pass for the question or the command around it.
    """
    # Also without colour: a line the terminal breaks itself would go on without a bar.
    width = max(console().width - len(BAR), 20) if _in_terminal() else None
    lines = [
        f"[muted]{BAR}[/muted]{escape(part)}"
        for line in _printable(_exact(value)).expandtabs(4).split("\n")
        for part in _broken(line, width)
    ]
    count = value.count("\n") + 1
    size = f"{count:,} {'line' if count == 1 else 'lines'}, {len(value):,} characters"
    return "\n".join([*lines, f"[muted]end of the value: {size}[/muted]"])


BAR = "  | "


def _exact(text: str) -> str:
    from texoflow.security.hidden import exact  # noqa: PLC0415

    return exact(text)


def _printable(text: str) -> str:
    """``text`` with characters this output cannot write as codes, before widths are measured."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        return "".join(c if c.encode(encoding, "ignore") else f"[U+{ord(c):04X}]" for c in text)
    return text


def _broken(line: str, width: int | None) -> list[str]:
    """``line`` in pieces of at most ``width`` columns (wide characters take two)."""
    from rich.cells import cell_len  # noqa: PLC0415

    if width is None or cell_len(line) <= width:
        return [line]
    pieces, start, used = [], 0, 0
    for at, character in enumerate(line):
        size = cell_len(character)
        if used + size > width:
            pieces.append(line[start:at])
            start, used = at, 0
        used += size
    return [*pieces, line[start:]]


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


__all__ = [
    "THEME",
    "console",
    "diagnostic",
    "escape",
    "framed",
    "plain",
    "say",
    "status",
    "table",
]
