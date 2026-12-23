"""Characters that show as nothing, or change what the text around them looks like.

A person approving a value must see all of it. Text that prints as nothing (zero-width characters,
tags, variation selectors) can carry data past them, and direction marks can make text read as
something else. ``visible`` shows them as codes; ``exact`` also marks long empty stretches, which
push text out of sight. The Studio does the same in ``frontend/src/lib/format.ts``: keep the two
alike.
"""

from __future__ import annotations

import re
import unicodedata

_CODES = re.compile(r"[^\n\t -~]")
_NOT_CONTROL = frozenset(
    {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2028, 0x2029, 0x2800, 0x3164, 0xFFA0}
    | {0x180B, 0x180C, 0x180D, 0x180F}
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)
"""Invisible characters that Unicode does not class as control or format characters."""
_EMOJI_STYLE = 0xFE0F
_JOINER = re.compile("(?<=.)[\u200c\u200d](?=.)")
_EMPTY_LINES = re.compile(r"\n(?:[^\S\n]*\n){5,}")
_WIDE_GAP = re.compile(r"[^\S\n]{40,}")


def is_hidden(character: str) -> bool:
    """Whether a character prints as nothing or controls how its neighbours print."""
    if character in "\n\t":
        return False
    return ord(character) in _NOT_CONTROL or unicodedata.category(character).startswith("C")


def _code(match: re.Match[str]) -> str:
    character = match.group()
    if not is_hidden(character):
        return character
    before = match.string[match.start() - 1] if match.start() else ""
    if ord(character) == _EMOJI_STYLE and before and unicodedata.category(before) in {"So", "Sm"}:
        return character  # the ordinary "show this symbol as an emoji" mark
    return f"[U+{ord(character):04X}]"


def _drop_joiner(match: re.Match[str]) -> str:
    around = match.string[max(0, match.start() - 1)], match.string[match.end()]
    seen = all(ord(c) == _EMOJI_STYLE or not (c.isspace() or is_hidden(c)) for c in around)
    return "" if seen else match.group()


def visible(text: str) -> str:
    """``text`` with every hidden character written as a code such as ``[U+200B]``."""
    return _CODES.sub(_code, text.replace("\r\n", "\n"))


def exact(text: str) -> str:
    """``visible``, with long empty stretches replaced by a note of their size."""
    shown = _EMPTY_LINES.sub(
        lambda m: f"\n[{m.group().count(chr(10)) - 1} empty lines]\n", visible(text)
    )
    return _WIDE_GAP.sub(lambda m: f" [{len(m.group())} spaces] ", shown)


def hidden_in(text: str) -> list[str]:
    """The codes of the hidden characters in ``text``, each once, in order.

    A single joiner between two visible characters is left out: several scripts and many emoji
    are written with it.
    """
    plain = _JOINER.sub(_drop_joiner, text.replace("[U+", ""))
    return list(dict.fromkeys(re.findall(r"\[(U\+[0-9A-F]{4,6})\]", visible(plain))))


__all__ = ["exact", "hidden_in", "is_hidden", "visible"]
