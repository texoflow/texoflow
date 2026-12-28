"""Reading and writing flow and agent files.

- Round-trip YAML (ruamel.yaml): comments, key order and formatting survive load → save.
- Edits from the editor are merged into the loaded tree, so hand-written comments are kept.
- New files are written in one canonical style: short maps and scalar lists in flow style.
- Writes are atomic (temporary file, then rename) and always use LF line endings.
- Safety: size limit, no aliases or anchors (no "billion laughs"), no custom tags,
  no duplicate keys, never constructs arbitrary objects.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import io
import json
import os
import re
import secrets
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, TypeVar, cast

from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.error import CommentMark, MarkedYAMLError, YAMLError
from ruamel.yaml.events import (
    AliasEvent,
    CollectionEndEvent,
    CollectionStartEvent,
    Event,
    NodeEvent,
    ScalarEvent,
)
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.scalarstring import (
    DoubleQuotedScalarString,
    FoldedScalarString,
    LiteralScalarString,
)
from ruamel.yaml.tokens import CommentToken

from texoflow.errors import Diagnostic, SpecError
from texoflow.spec.agent import AgentSpec
from texoflow.spec.explain import diagnose
from texoflow.spec.flow import FlowSpec
from texoflow.spec.layout import Layout
from texoflow.spec.nodes import NODE_CLASSES
from texoflow.spec.tests import FlowTests

MAX_FILE_BYTES = 262_144  # 256 KiB: far beyond any real flow
MAX_NESTING = 64
FLOW_SUFFIX = ".flow.yaml"
AGENT_SUFFIX = ".agent.yaml"
LAYOUT_SUFFIX = ".layout.json"
_KEY_PRIORITY = ("version", "id", "name", "type", "description")
_KEY_LAST = ("retry", "timeout_s", "fallback_model")
_FLOW_STYLE_MAX_WIDTH = 72
_LINE_BREAKS = re.compile("[\x85\u2028\u2029]")

FILES_CAN_BE_BUSY = os.name == "nt"
BUSY_READ_S = 0.5
BUSY_WRITE_S = 2.0
"""How long to wait for a file that another program holds."""

M = TypeVar("M", bound=BaseModel)
T = TypeVar("T")


class _UnreadableValueError(MarkedYAMLError):
    """A value written like a number or a date that is neither, such as ``-_`` or ``2026-13-01``."""


class _Constructor(RoundTripConstructor):
    """Says where such a value is: ruamel only raises a bare IndexError or ValueError."""

    def construct_non_recursive_object(self, node: Any, tag: str | None = None) -> Any:
        try:
            return super().construct_non_recursive_object(node, tag)
        except (IndexError, ValueError):
            if not isinstance(node, ScalarNode):
                raise
            raise _UnreadableValueError(
                problem="a value looks like a number or a date, but is not a valid one",
                problem_mark=node.start_mark,
            ) from None


def _yaml() -> YAML:
    yaml = YAML(typ="rt", pure=True)
    yaml.Constructor = _Constructor
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096  # never re-wrap long lines
    yaml.preserve_quotes = True
    yaml.allow_duplicate_keys = False
    return yaml


# ------------------------------------------------------------------ reading


def when_free(action: Callable[[], T], wait_s: float) -> T:
    """Do something with a file, and wait a moment if another program holds it.

    Windows does not replace a file that is being read, or read one that is being replaced. A virus
    scanner, an editor or our own file watcher holds one for an instant, often right after a save.
    """
    end = time.monotonic() + wait_s
    while True:
        try:
            return action()
        except PermissionError:
            if not FILES_CAN_BE_BUSY or time.monotonic() >= end:
                raise
            time.sleep(0.01)


def read_text(path: Path) -> str:
    """Read a UTF-8 file with a size limit."""
    try:
        size = when_free(path.stat, BUSY_READ_S).st_size
    except FileNotFoundError:
        raise SpecError(
            [
                Diagnostic(
                    f"File not found: {path.as_posix()}",
                    "Check the path."
                    if path.is_absolute()
                    else f"Check the path; it was looked up from {Path.cwd().as_posix()}.",
                    file=path,
                    code="not_found",
                )
            ]
        ) from None
    except OSError as exc:
        raise _unreadable(path, exc) from None
    if size > MAX_FILE_BYTES:
        raise SpecError(
            [
                Diagnostic(
                    f"File is {size:,} bytes; the limit is {MAX_FILE_BYTES:,}.",
                    "Split it into smaller flows, or move long prompts into prompts/*.md files.",
                    file=path,
                    code="too_large",
                )
            ]
        )
    try:
        return when_free(lambda: path.read_text(encoding="utf-8-sig"), BUSY_READ_S)
    except OSError as exc:  # a folder, no permission, or open in another program
        raise _unreadable(path, exc) from None
    except UnicodeDecodeError:
        raise SpecError(
            [
                Diagnostic(
                    "File is not valid UTF-8 text.", "Save it as UTF-8.", file=path, code="encoding"
                )
            ]
        ) from None


def _unreadable(path: Path, exc: OSError) -> SpecError:
    return SpecError(
        [
            Diagnostic(
                f"{path.name} could not be read: {exc.strerror or type(exc).__name__}.",
                "Check that it is a file, that you may read it, and that no program locks it.",
                file=path,
                code="unreadable",
            )
        ]
    )


_FLOW_OPEN, _FLOW_CLOSE = "[{", "]}"


def _surely_too_deep(  # noqa: PLR0911, PLR0912, PLR0915 - one state machine reads best whole
    text: str, limit: int = MAX_NESTING
) -> int | None:
    """The line where flow brackets certainly nest past ``limit``, or None when unsure.

    A linear pre-check for inputs like ``[[[[...`` that the YAML scanner is slow to reject.
    It follows only the plainest YAML: keys and values of letters and digits, ``- `` items and
    flow brackets. At anything else (quotes, comments, block scalars, anchors, tags, other
    indicators, tabs, a line that may continue a scalar) it gives up and leaves the decision
    to the parser. Brackets count only where a node starts, so it never rejects a file the
    parser would accept at that depth (block nesting only adds to the real depth).
    """
    depth = 0
    line = 1
    expect_node = True  # a '[' or '{' here opens a collection
    dash = False  # a '-' at node start: an item if a space follows, else a scalar
    in_scalar = False
    scalar_indent: int | None = None  # deeper lines may continue the scalar
    indent = 0
    at_line_start = True
    first_on_line = True
    previous = "\n"
    for ch in text:
        if ch == "\n":
            if dash or (in_scalar and depth > 0):
                return None
            line += 1
            at_line_start = first_on_line = True
            indent = 0
            previous = ch
            continue
        if at_line_start:
            if ch == " ":
                indent += 1
                previous = ch
                continue
            at_line_start = False
            if depth == 0:
                if in_scalar and (scalar_indent is None or indent > scalar_indent):
                    return None  # may continue a multi-line plain scalar
                in_scalar = False
                expect_node = True
        if dash:
            dash = False
            if ch == " ":
                expect_node = True
                previous = ch
                first_on_line = False
                continue
            expect_node = False  # '-x' is a plain scalar
            in_scalar = True
            scalar_indent = None
        if ch == "\t" or (ch == "#" and previous in " \n"):
            return None
        if expect_node:
            if ch in _FLOW_OPEN:
                depth += 1
                if depth > limit:
                    return line
            elif ch == "-":
                dash = True
            elif ch == " ":
                pass
            elif ch.isalnum() or ch == "_":
                expect_node = False
                in_scalar = True
                # After "key: " or "- " a value continues only on deeper lines; a scalar that
                # starts a line (a key, or a bare top-level scalar) may continue on any line.
                scalar_indent = None if first_on_line else indent
            elif ch in _FLOW_CLOSE and depth > 0:
                depth -= 1
                expect_node = False
            elif ch == "," and depth > 0:
                pass  # an empty entry: still at node start
            else:
                return None  # any other indicator: not plain enough to judge
        elif in_scalar:
            if ch == ":":
                pass  # decided by the next character
            elif ch == " " and previous == ":":
                in_scalar = False
                expect_node = True
            elif depth > 0 and ch in _FLOW_CLOSE + ",":
                in_scalar = False
                if ch == ",":
                    expect_node = True
                else:
                    depth -= 1
            elif depth > 0 and ch in _FLOW_OPEN:
                return None
        # Below: just after a closing bracket.
        elif ch in _FLOW_CLOSE and depth > 0:
            depth -= 1
        elif (ch == "," and depth > 0) or (ch == " " and previous == ":"):
            expect_node = True
        elif ch not in ": ":
            return None
        previous = ch
        first_on_line = False
    return None


def _safe_events(loader: YAML, text: str, file: Path | None) -> list[Event]:
    """What the parser finds in the text, all of it checked before anything is constructed.

    Fails on anchors, aliases, tags and deep nesting.
    Events are read lazily, so a document that nests too deeply is stopped as soon as it
    passes the limit, before the parser has to work through the rest of it.
    """
    too_deep = _surely_too_deep(text)
    if too_deep is not None:
        raise SpecError(
            [
                Diagnostic(
                    f"The file is nested more than {MAX_NESTING} levels deep.",
                    "Flatten the structure.",
                    file=file,
                    line=too_deep,
                    code="too_deep",
                )
            ]
        )
    depth = 0
    events = []
    for event in loader.parse(io.StringIO(text)):
        events.append(event)
        problem = None
        if isinstance(event, CollectionStartEvent):
            depth += 1
        elif isinstance(event, CollectionEndEvent):
            depth -= 1
        if depth > MAX_NESTING:
            problem = (
                f"The file is nested more than {MAX_NESTING} levels deep.",
                "Flatten the structure.",
            )
        elif isinstance(event, AliasEvent) or (
            isinstance(event, NodeEvent) and event.anchor is not None
        ):
            problem = (
                "YAML anchors and aliases (& and *) are not supported in Texo Flow files.",
                "Write the repeated value out in full.",
            )
        elif isinstance(event, ScalarEvent | CollectionStartEvent) and event.tag is not None:
            problem = (
                "YAML tags (words that start with !) are not supported.",
                "Remove the tag; quote the value if it should be text.",
            )
        elif isinstance(event, ScalarEvent) and event.value == "<<" and not event.style:
            problem = (
                "YAML merge keys (<<) are not supported in Texo Flow files.",
                "Write the fields out in full.",
            )
        if problem is not None:
            line = event.start_mark.line + 1 if event.start_mark else None
            code = "too_deep" if depth > MAX_NESTING else "unsafe_yaml"
            raise SpecError([Diagnostic(problem[0], problem[1], file=file, line=line, code=code)])
    _keep_both_comments(events)
    return events


def _keep_both_comments(events: list[Event]) -> None:
    """Hand the comment above a one-line item (``- [a, b]  # why``) to the item before it.

    The library keeps one comment for such an item. With another one beside it, the one above
    would be lost, unless it stands with the item before, where the library writes it too.
    """
    open_at: list[int] = []
    for at, event in enumerate(events):
        if isinstance(event, CollectionStartEvent):
            open_at.append(at)
        elif isinstance(event, CollectionEndEvent):
            first = open_at.pop()
            start = cast(CollectionStartEvent, events[first])
            above = start.comment[1] if start.flow_style and start.comment else None
            before = events[first - 1]
            if (
                above
                and event.comment
                and isinstance(before, CollectionEndEvent)
                and before.comment is None
            ):
                text = "".join(" " * token.start_mark.column + token.value for token in above)
                before.comment = [CommentToken(f"\n{text}", above[0].start_mark, None), None]
                start.comment = None


def parse_yaml(text: str, file: Path | None = None) -> CommentedMap:
    """Parse YAML text into a round-trip tree; the document must be a mapping."""
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise SpecError(
            [
                Diagnostic(
                    f"Document is larger than {MAX_FILE_BYTES // 1024} KiB.",
                    "Split it up.",
                    file=file,
                    code="too_large",
                )
            ]
        )
    loader = _yaml()  # ruamel round-trip loader: never constructs arbitrary objects
    try:
        # The parser hands out the checked events again: reading the text is most of the work.
        loader.parser.state = iter(_safe_events(loader, text, file)).__next__
        tree = loader.constructor.get_single_data()
    except SpecError:
        raise
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line = mark.line + 1 if mark is not None else None
        what = (exc.problem or exc.context or "invalid YAML").strip().rstrip(".")
        fix = "Check indentation and quoting near this line."
        if "duplicate key" in str(exc).lower():
            what, fix = "A key appears twice in the same mapping", "Remove one of them."
        elif isinstance(exc, _UnreadableValueError):
            fix = "Correct it, or put it in quotes if it is text."
        raise SpecError(
            [Diagnostic(f"Invalid YAML: {what}.", fix, file=file, line=line, code="yaml_syntax")]
        ) from None
    except (YAMLError, RecursionError, ValueError) as exc:
        raise SpecError(
            [
                Diagnostic(
                    f"Invalid YAML: {type(exc).__name__}.",
                    "Check the file is ordinary, not deeply nested, YAML.",
                    file=file,
                    code="yaml_syntax",
                )
            ]
        ) from None
    if not isinstance(tree, CommentedMap):
        raise SpecError(
            [
                Diagnostic(
                    "The file must be a YAML mapping (key: value lines).",
                    "Start with 'version: 1'.",
                    file=file,
                    line=1,
                    code="not_mapping",
                )
            ]
        )
    return tree


def to_plain(value: Any) -> Any:  # noqa: PLR0911 - one return per plain type
    """Convert a round-trip tree into plain dicts, lists, str, int, float, bool, None."""
    if isinstance(value, Mapping):
        return {_text(str(k)): to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    # ruamel returns int and float subclasses (ScalarInt, ScalarFloat): make them plain.
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, dt.date | dt.datetime):
        return value.isoformat()
    return _text(str(value))


def _text(value: str) -> str:
    """Join surrogate pairs (YAML/JSON escapes like "\\ud83d\\ude00"); refuse lone halves."""
    if not any("\ud800" <= char <= "\udfff" for char in value):
        return value
    joined = value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if "\ufffd" in joined and "\ufffd" not in value:
        raise UnicodeError("text contains an invalid character (a lone surrogate)")
    return joined


# ------------------------------------------------------------- validation


def validate(model: type[M], tree: Any, file: Path | None = None) -> M:
    """Validate a parsed tree against a file model, with plain-language errors."""
    try:
        return model.model_validate(to_plain(tree))
    except UnicodeError:
        raise SpecError(
            [
                Diagnostic(
                    "The file contains an invalid character.",
                    "Remove escaped characters such as \\ud800 that do not form a valid pair.",
                    file=file,
                    code="encoding",
                )
            ]
        ) from None
    except ValidationError as exc:
        raise SpecError(diagnose(exc.errors(), tree, file, model)) from None


# ---------------------------------------------------------------- writing


def _ordered_keys(data: Mapping[str, Any]) -> list[str]:
    first = [k for k in _KEY_PRIORITY if k in data]
    last = [k for k in _KEY_LAST if k in data and k not in first]
    return first + [k for k in data if k not in first and k not in last] + last


def _flow_style_ok(value: Mapping[str, Any]) -> bool:
    """Short maps of scalars (or one scalar list, like an enum) read best on one line."""
    if not value or value.get("type") in NODE_CLASSES or not _short_enough(value):
        return False
    values = list(value.values())
    if any(isinstance(v, str) and "\n" in v for v in values):
        return False
    if all(_is_scalar(v) for v in values):
        return True
    lists = [v for v in values if isinstance(v, list)]
    return (
        len(lists) == 1
        and all(_is_scalar(i) for i in lists[0])
        and all(_is_scalar(v) or v is lists[0] for v in values)
    )


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _short_enough(value: Any) -> bool:
    return len(json.dumps(value, ensure_ascii=False)) <= _FLOW_STYLE_MAX_WIDTH


def to_tree(value: Any) -> Any:
    """Build a round-trip tree in canonical style from plain data."""
    if isinstance(value, Mapping):
        node = CommentedMap()
        for key in _ordered_keys(value):
            node[key] = to_tree(value[key])
        if _flow_style_ok(value):
            node.fa.set_flow_style()
        return node
    if isinstance(value, list):
        seq = CommentedSeq(to_tree(v) for v in value)
        if all(_is_scalar(v) for v in value) and _short_enough(value):
            seq.fa.set_flow_style()
        return seq
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    if isinstance(value, str) and (_LINE_BREAKS.search(value) or value.startswith(("?", ":"))):
        # Written as they are, line breaks would be read back with the indent added, and "?" or
        # ":" in a map on one line as the start of a key or a value.
        return DoubleQuotedScalarString(value)
    return value


def merge_into(tree: CommentedMap, data: Mapping[str, Any]) -> None:
    """Update a whole file's ``tree`` to equal ``data``, keeping comments and style if unchanged."""
    at_the_end = _comment_lines(_merge_map(tree, data))
    if at_the_end:  # nothing comes after them
        tree.ca.comment = tree.ca.comment or [None, []]  # the end is only written if this is there
        tree.ca.end = [*tree.ca.end, *at_the_end]


def _merge_map(tree: CommentedMap, data: Mapping[str, Any]) -> list[str]:
    """Returns the comment lines at its end that belong to what comes after ``tree``."""
    keys, left = list(tree), []
    names = {key: _text(str(key)) for key in keys}  # YAML reads the key 1 as a number
    for key, following in zip(keys, [*keys[1:], None], strict=True):
        name = names[key]
        if name not in data:
            below = _cut_below(tree, key, tree.lc.col)
            del tree[key]
        elif _same(to_plain(tree[key]), data[name]):
            continue
        else:
            below = _update(tree, key, data[name])
        if following is None:
            left = below
        else:
            _put_above(tree, following, below)
    if (
        keys and keys[-1] in tree and data.keys() - set(names.values())
    ):  # more is added after the last one
        left += _cut_below(tree, keys[-1], (tree.lc.col or 0) - 1)
    known = set(names.values())
    for key, new in data.items():
        if key not in known:
            tree[key] = to_tree(new)
    return left


def _update(tree: CommentedMap | CommentedSeq, key: Any, new: Any) -> list[str]:
    """Change one value. Returns the comment lines below it that belong to what comes after."""
    old = tree[key]
    if new and isinstance(old, CommentedMap) and isinstance(new, Mapping):
        return _merge_map(old, new)
    if new and isinstance(old, CommentedSeq) and isinstance(new, list):
        return _merge_list(old, new)
    below = [] if _keeps_comments(old) else _cut_below(tree, key, tree.lc.col)
    if isinstance(old, (CommentedMap, CommentedSeq)) and not old.fa.flow_style():
        _lift_comments(tree, key)
    tree[key] = to_tree(new)
    return below


def _keeps_comments(old: Any) -> bool:
    """Whether the comments around a value are kept by the list or mapping that it is in."""
    return not isinstance(
        old, (CommentedMap, CommentedSeq, LiteralScalarString, FoldedScalarString)
    )


def _cut_below(tree: CommentedMap | CommentedSeq, key: Any, column: int | None) -> list[str]:
    """Take away the comment lines below a value that start at ``column`` or further left.

    The parser keeps them with the last value above them, however deep that is. They are about
    what comes next, and would be lost with the value.
    """
    value = tree[key]
    if isinstance(value, (CommentedMap, CommentedSeq)) and value and not value.fa.flow_style():
        last = list(value)[-1] if isinstance(value, CommentedMap) else len(value) - 1
        below = _cut_below(value, last, column)
        # What stands below a last item in one line is kept with the list, not with the item.
        at = next(
            (
                at
                for at, token in enumerate(value.ca.end)
                if token.value.strip() and token.start_mark.column <= (column or 0)
            ),
            len(value.ca.end),
        )
        for token in value.ca.end[at:]:
            below += [" " * token.start_mark.column + line for line in token.value.splitlines()]
        value.ca.end = value.ca.end[:at]
        return below
    place = 2 if isinstance(tree, CommentedMap) else 0
    slots = tree.ca.items.get(key)
    token = slots[place] if slots else None
    if token is None:
        return []
    # After a block of text, the comment starts on a line of its own; else beside the value.
    block = isinstance(value, (LiteralScalarString, FoldedScalarString))
    beside, _, text = ("", "", token.value) if block else token.value.partition("\n")
    if block and not text.startswith("\n"):
        text = " " * token.start_mark.column + text
    lines: list[str] = text.split("\n")[:-1]
    start = next(
        (
            at
            for at, line in enumerate(lines)
            if line.strip() and len(line) - len(line.lstrip()) <= (column or 0)
        ),
        len(lines),
    )
    while start and start < len(lines) and not lines[start - 1].strip():
        start -= 1  # with the empty lines above it
    if start < len(lines):
        kept = "".join(f"{line}\n" for line in lines[:start])
        kept = kept.lstrip(" ") if block else f"{beside}\n{kept}"
        slots[place] = CommentToken(kept, token.start_mark, None) if kept.strip() else None
    return lines[start:]


def _lift_comments(tree: CommentedMap | CommentedSeq, key: Any) -> None:
    """Put comments between a key and its block above the key: only a block can follow them."""
    slots = tree.ca.items.get(key)
    if isinstance(tree, CommentedMap) and slots:
        text = "".join(token.value for token in (slots[2], *(slots[3] or [])) if token)
        slots[2] = slots[3] = None
        indent = " " * (tree.lc.col or 0)
        _put_above(tree, key, [indent + line.strip() for line in text.splitlines() if line.strip()])


def _put_above(tree: CommentedMap | CommentedSeq, key: Any, lines: list[str]) -> None:
    if not lines:
        return
    slots = tree.ca.items.setdefault(key, [None, None, None, None])
    slots[1] = [*_comment_lines(lines), *(slots[1] or [])]


def _comment_lines(lines: list[str]) -> list[CommentToken]:
    return [
        CommentToken(f"{line.strip()}\n", CommentMark(len(line) - len(line.lstrip())), None)
        for line in lines
    ]


def _same(old: Any, new: Any) -> bool:
    """Equal, and of the same kind: for Python alone, ``1`` and ``true`` are equal."""
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        return old.keys() == new.keys() and all(_same(old[k], new[k]) for k in old)
    if isinstance(old, list) and isinstance(new, list):
        return len(old) == len(new) and all(map(_same, old, new))
    return bool(old == new) and isinstance(old, bool) == isinstance(new, bool)


def _merge_list(tree: CommentedSeq, data: list[Any]) -> list[str]:
    """Update a list in place. Items that stay keep their comments, wherever they move to.

    Returns the comment lines at its end that belong to what comes after ``tree``.
    """
    left: list[str] = []

    def move(lines: list[str], index: int) -> None:
        if index < len(tree):
            _put_above(tree, index, lines)
        else:
            left.extend(lines)

    before = [json.dumps(to_plain(item), sort_keys=True) for item in tree]
    after = [json.dumps(item, sort_keys=True) for item in data]
    changes = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
    for _, start, end, new_start, new_end in reversed(  # from the end: positions stay right
        [change for change in changes if change[0] != "equal"]
    ):
        both = min(end - start, new_end - new_start)
        if start + both < end:
            below = _cut_below(tree, end - 1, tree.lc.col)
            for index in reversed(range(start + both, end)):
                del tree[index]
            move(below, start + both)
        elif new_start + both < new_end and tree and end == len(tree):
            left += _cut_below(tree, end - 1, (tree.lc.col or 0) - 1)
        for offset, item in enumerate(data[new_start + both : new_end]):
            tree.insert(start + both + offset, to_tree(item))
        for offset in reversed(range(both)):
            move(_update(tree, start + offset, data[new_start + offset]), start + offset + 1)
    return left


def dump_tree(tree: Any) -> str:
    stream = io.StringIO()
    _yaml().dump(tree, stream)
    return stream.getvalue()


def model_data(model: BaseModel) -> dict[str, Any]:
    """The fields a person wrote (or set later), as plain JSON-compatible data.

    Fields set to None are left out: clearing a field removes its key from the file.
    """
    data: dict[str, Any] = model.model_dump(
        mode="json", by_alias=True, exclude_unset=True, exclude_none=True
    )
    return data


def canonical_tree(data: Mapping[str, Any]) -> CommentedMap:
    """The canonical tree for a whole file: block style at the top level."""
    tree = to_tree(data)
    if not isinstance(tree, CommentedMap):  # pragma: no cover - data is always a mapping
        raise TypeError("a file must be a mapping")
    tree.fa.set_block_style()
    return tree


def dump_model(model: BaseModel) -> str:
    """A new file's text, in canonical style."""
    return dump_tree(canonical_tree(model_data(model)))


def atomic_write(path: Path, text: str) -> None:
    """Write via a temporary file in the same folder, then rename over the target."""
    try:
        _write_and_rename(path, text)
    except PermissionError:
        raise SpecError(
            [
                Diagnostic(
                    f"{path.name} could not be saved: it is open in another program, or you may "
                    "not write there. The file was not changed.",
                    "Close programs that use the file, check that it and its folder are not "
                    "write-protected, and save again.",
                    file=path,
                    code="unwritable",
                )
            ]
        ) from None


def _write_and_rename(path: Path, text: str) -> None:
    """Write next to the file, then take its place: nobody ever sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    # Not tempfile: its files are for one user only, and this one takes the place of a file that
    # the rest of a team may read. The umask applies; O_EXCL never follows or reuses a file.
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    try:
        with contextlib.suppress(OSError):  # a new file, or a system without modes
            tmp.chmod(stat.S_IMODE(path.stat().st_mode))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        when_free(lambda: tmp.replace(path), BUSY_WRITE_S)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# -------------------------------------------------------------- documents


def _reads_back(text: str, data: Mapping[str, Any]) -> bool:
    try:
        return _same(to_plain(parse_yaml(text)), data)
    except (SpecError, UnicodeError):
        return False


@dataclass
class Document(Generic[M]):
    """A loaded file: its validated model and the round-trip tree it came from."""

    path: Path
    model: M
    tree: CommentedMap

    def to_text(self) -> str:
        """The file text, with the model's current values merged into the original tree.

        It is read back first: comments are worth less than a file that says what it should.
        """
        data = model_data(self.model)
        if self.tree:
            merge_into(self.tree, data)
            text = dump_tree(self.tree)
            if _reads_back(text, data):
                return text
        self.tree = canonical_tree(data)
        text = dump_tree(self.tree)
        if not _reads_back(text, data):
            raise SpecError(
                [
                    Diagnostic(
                        "This cannot be written so that it reads back the same.",
                        "This looks like a bug in Texo Flow; please report it with the text you "
                        "changed last. The file was not changed.",
                        file=self.path,
                        code="not_writable",
                    )
                ]
            )
        return text

    def save(self, path: Path | None = None) -> None:
        target = path or self.path
        atomic_write(target, self.to_text())
        self.path = target


def _load(model: type[M], path: Path, text: str | None = None) -> Document[M]:
    path = Path(path)
    tree = parse_yaml(read_text(path) if text is None else text, path)
    return Document(path=path, model=validate(model, tree, path), tree=tree)


def load_flow(path: Path, text: str | None = None) -> Document[FlowSpec]:
    """Load and validate a ``*.flow.yaml`` file (structure only; see ``texoflow.compile``).

    ``text`` is what the file holds, if that was read already.
    """
    return _load(FlowSpec, path, text)


def load_tests(path: Path) -> Document[FlowTests]:
    """Load and validate a ``*.test.yaml`` file."""
    return _load(FlowTests, path)


def load_agent(path: Path, text: str | None = None) -> Document[AgentSpec]:
    """Load and validate an ``*.agent.yaml`` file. Its id must match the file name.

    ``text`` is what the file holds, if that was read already.
    """
    doc = _load(AgentSpec, path, text)
    expected = Path(path).name.removesuffix(AGENT_SUFFIX)
    if doc.model.id != expected:
        line = doc.tree.lc.key("id")[0] + 1
        raise SpecError(
            [
                Diagnostic(
                    f"Agent id '{doc.model.id}' does not match the file name '{Path(path).name}'.",
                    f"Rename the file to '{doc.model.id}{AGENT_SUFFIX}' or set 'id: {expected}'.",
                    file=Path(path),
                    line=line,
                    code="id_mismatch",
                )
            ]
        )
    return doc


def new_document(model: M, path: Path) -> Document[M]:
    """Wrap a model created in code or in the editor, ready to save in canonical style."""
    return Document(path=Path(path), model=model, tree=CommentedMap())


def load_layout(path: Path) -> Layout:
    """Load a ``*.layout.json`` file; a missing file means an empty layout."""
    if not Path(path).exists():
        return Layout()
    text = read_text(Path(path))
    try:
        return Layout.model_validate_json(text)
    except ValidationError as exc:
        raise SpecError(
            [
                Diagnostic(
                    f"Layout file is not valid: {exc.errors()[0]['msg']}.",
                    "Delete the file; positions are rebuilt automatically.",
                    file=Path(path),
                    code="layout",
                )
            ]
        ) from None


def save_layout(layout: Layout, path: Path) -> None:
    atomic_write(Path(path), layout.model_dump_json(indent=2) + "\n")
