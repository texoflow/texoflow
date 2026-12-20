"""Reading and writing flow and agent files.

- Round-trip YAML (ruamel.yaml): comments, key order and formatting survive load → save.
- Edits from the editor are merged into the loaded tree, so hand-written comments are kept.
- New files are written in one canonical style: short maps and scalar lists in flow style.
- Writes are atomic (temporary file, then rename) and always use LF line endings.
- Safety: size limit, no aliases or anchors (no "billion laughs"), no custom tags,
  no duplicate keys, never constructs arbitrary objects.
"""

from __future__ import annotations

import datetime as dt
import difflib
import io
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.events import (
    AliasEvent,
    CollectionEndEvent,
    CollectionStartEvent,
    NodeEvent,
    ScalarEvent,
)

from texoflow.errors import Diagnostic, SpecError
from texoflow.spec.agent import AgentSpec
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

M = TypeVar("M", bound=BaseModel)


def _yaml() -> YAML:
    yaml = YAML(typ="rt", pure=True)
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096  # never re-wrap long lines
    yaml.preserve_quotes = True
    yaml.allow_duplicate_keys = False
    return yaml


# ------------------------------------------------------------------ reading


def read_text(path: Path) -> str:
    """Read a UTF-8 file with a size limit."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise SpecError(
            [
                Diagnostic(
                    f"File not found: {path.as_posix()}",
                    "Check the path.",
                    file=path,
                    code="not_found",
                )
            ]
        ) from None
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
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise SpecError(
            [
                Diagnostic(
                    "File is not valid UTF-8 text.", "Save it as UTF-8.", file=path, code="encoding"
                )
            ]
        ) from None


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


def _reject_unsafe_constructs(loader: YAML, text: str, file: Path | None) -> None:
    """Fail on anchors, aliases, tags and deep nesting before anything is constructed.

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
    for event in loader.parse(io.StringIO(text)):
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
                f"YAML tags such as '{event.tag}' are not supported.",
                "Remove the tag; quote the value if it should be text.",
            )
        if problem is not None:
            line = event.start_mark.line + 1 if event.start_mark else None
            code = "too_deep" if depth > MAX_NESTING else "unsafe_yaml"
            raise SpecError([Diagnostic(problem[0], problem[1], file=file, line=line, code=code)])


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
        _reject_unsafe_constructs(loader, text, file)
        tree = loader.load(text)
    except SpecError:
        raise
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line = mark.line + 1 if mark is not None else None
        what = (exc.problem or exc.context or "invalid YAML").strip().rstrip(".")
        fix = "Check indentation and quoting near this line."
        if "duplicate key" in str(exc).lower():
            what, fix = "A key appears twice in the same mapping", "Remove one of them."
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


def _vocabulary() -> list[str]:
    """Every field name used in Texo Flow files, for "did you mean" suggestions."""
    from texoflow.spec import agent, common, fields, flow, nodes  # noqa: PLC0415

    words: set[str] = set()
    for module in (agent, common, fields, flow, nodes):
        for obj in vars(module).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel):
                for name, info in obj.model_fields.items():
                    words.add(info.alias or name)
    return sorted(words)


def _suggest(word: str, options: Iterable[str]) -> str:
    match = difflib.get_close_matches(word, list(options), n=1, cutoff=0.6)
    return f" Did you mean '{match[0]}'?" if match else ""


def line_of(tree: Any, loc: tuple[int | str, ...]) -> tuple[int | None, list[str]]:
    """Walk ``loc`` through the tree; return the best line and the readable path."""
    line: int | None = None
    path: list[str] = []
    current = tree
    for part in loc:
        if isinstance(current, CommentedMap):
            if part in current:
                key_line = current.lc.key(part)[0] if hasattr(current, "lc") else None
                line = key_line + 1 if key_line is not None else line
                path.append(str(part))
                current = current[part]
                continue
            if current.get("type") == part:
                continue  # discriminator tag inserted by pydantic
            if part == "[key]":
                continue
            path.append(str(part))
            current = None
        elif isinstance(current, CommentedSeq) and isinstance(part, int) and part < len(current):
            line = current.lc.item(part)[0] + 1
            path.append(str(part))
            current = current[part]
        else:
            path.append(str(part))
            current = None
    return line, path


def _diagnostic(err: ErrorDetails, tree: Any, file: Path | None) -> Diagnostic:
    loc = tuple(err["loc"])
    line, path = line_of(tree, loc)
    where = ".".join(path) or "file"
    node = path[1] if len(path) > 1 and path[0] == "nodes" else None
    kind, msg = err["type"], err["msg"]
    key = path[-1] if path else ""
    if kind == "missing":
        parent = ".".join(path[:-1]) or "the top level"
        return Diagnostic(
            f"'{key}' is required.",
            f"Add '{key}:' under {parent}.",
            file=file,
            line=line,
            node=node,
            code="missing",
        )
    if kind == "extra_forbidden":
        return Diagnostic(
            f"Unknown field '{key}' at {where}.",
            ("Remove it." + _suggest(key, _vocabulary())).strip(),
            file=file,
            line=line,
            node=node,
            code="unknown_field",
        )
    if kind == "union_tag_invalid":
        tag = str((err.get("ctx") or {}).get("tag", ""))
        return Diagnostic(
            f"Unknown node type '{tag}'.",
            f"Use one of: {', '.join(NODE_CLASSES)}.{_suggest(tag, NODE_CLASSES)}",
            file=file,
            line=line,
            node=node,
            code="unknown_node_type",
        )
    if kind == "union_tag_not_found":
        return Diagnostic(
            "Node has no 'type'.",
            f"Add 'type:' with one of: {', '.join(NODE_CLASSES)}.",
            file=file,
            line=line,
            node=node,
            code="missing",
        )
    if path and path[0] == "version" and len(path) == 1:
        return Diagnostic(
            "Unsupported file version.", "Use 'version: 1'.", file=file, line=line, code="version"
        )
    if kind == "value_error":
        msg = msg.removeprefix("Value error, ")
    return Diagnostic(
        f"{where}: {msg}.".replace("..", "."),
        "Correct the value; see the file format reference.",
        file=file,
        line=line,
        node=node,
        code=kind,
    )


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
        raise SpecError([_diagnostic(e, tree, file) for e in exc.errors()]) from None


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
    return value


def merge_into(tree: CommentedMap, data: Mapping[str, Any]) -> None:
    """Update ``tree`` in place to equal ``data``, keeping comments and style where unchanged."""
    for key in [k for k in tree if k not in data]:
        del tree[key]
    for key, new in data.items():
        if key not in tree:
            tree[key] = to_tree(new)
            continue
        old = tree[key]
        if to_plain(old) == new:
            continue
        if isinstance(old, CommentedMap) and isinstance(new, Mapping):
            merge_into(old, new)
        elif isinstance(old, CommentedSeq) and isinstance(new, list):
            replacement = to_tree(new)
            if old.fa.flow_style() and isinstance(replacement, CommentedSeq):
                replacement.fa.set_flow_style()
            tree[key] = replacement
        else:
            tree[key] = to_tree(new)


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
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# -------------------------------------------------------------- documents


@dataclass
class Document(Generic[M]):
    """A loaded file: its validated model and the round-trip tree it came from."""

    path: Path
    model: M
    tree: CommentedMap

    def to_text(self) -> str:
        """The file text, with the model's current values merged into the original tree."""
        data = model_data(self.model)
        if not self.tree:
            self.tree = canonical_tree(data)
        else:
            merge_into(self.tree, data)
        return dump_tree(self.tree)

    def save(self, path: Path | None = None) -> None:
        target = path or self.path
        atomic_write(target, self.to_text())
        self.path = target


def _load(model: type[M], path: Path) -> Document[M]:
    path = Path(path)
    tree = parse_yaml(read_text(path), path)
    return Document(path=path, model=validate(model, tree, path), tree=tree)


def load_flow(path: Path) -> Document[FlowSpec]:
    """Load and validate a ``*.flow.yaml`` file (structure only; see ``texoflow.compile``)."""
    return _load(FlowSpec, path)


def load_tests(path: Path) -> Document[FlowTests]:
    """Load and validate a ``*.test.yaml`` file."""
    return _load(FlowTests, path)


def load_agent(path: Path) -> Document[AgentSpec]:
    """Load and validate an ``*.agent.yaml`` file. Its id must match the file name."""
    doc = _load(AgentSpec, path)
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
