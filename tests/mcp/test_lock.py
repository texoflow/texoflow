"""``mcp.lock``: what it may hold, and what is refused."""

from __future__ import annotations

import json

import pytest

from texoflow.errors import SpecError
from texoflow.mcp.lock import LOCK_NAME, Definition, Lock, problem_in, read_lock, write_lock

READ = Definition(
    description="Read a note.",
    input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
    title="Read",
    hints={"readOnlyHint": True},
)


def test_it_comes_back_as_it_was_saved(tmp_path):
    assert read_lock(tmp_path) == Lock()
    write_lock(tmp_path, Lock({"web": {"b": READ, "a": Definition()}, "empty": {}}))
    text = (tmp_path / LOCK_NAME).read_text(encoding="utf-8")
    assert text.index('"a"') < text.index('"b"')
    assert "empty" not in text
    assert read_lock(tmp_path) == Lock({"web": {"a": Definition(), "b": READ}})


def nested(depth):
    schema = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "object", "properties": {"x": schema}}
    return schema


@pytest.mark.parametrize(
    ("name", "definition", "why"),
    [
        ("read note", READ, "characters that tools may not have"),
        ("rеad", READ, "characters that tools may not have"),  # Cyrillic  # noqa: RUF001
        ("read", Definition(description="a\u200bb"), "do not show on screen (U+200B)"),
        (
            "read",
            Definition(input_schema={"type": "object", "properties": {"a\U000e0041": {}}}),
            "do not show on screen",
        ),
        ("read", Definition(hints={"title": "\u202ex"}), "do not show on screen"),
        ("read", Definition(description="x" * 50_001), "more than 50,000 bytes"),
        ("read", Definition(input_schema={"type": "string"}), "input schema that is not an object"),
        ("read", Definition(input_schema={}), "input schema that is not an object"),
        ("read", Definition(output_schema={"type": "array"}), "output schema that is not"),
        ("read", Definition(input_schema=nested(15)), "20 levels"),
        (
            "read",
            Definition(
                input_schema={"type": "object", "allOf": [{"$ref": "https://x.example/schema"}]}
            ),
            "address outside",
        ),
        (
            "read",
            Definition(input_schema={"type": "object", "default": float("nan")}),
            "not plain JSON",
        ),
    ],
)
def test_definitions_that_are_refused(tmp_path, name, definition, why):
    assert why in problem_in(name, definition)
    data = {"version": 1, "servers": {"s": {name: definition.data}}}
    (tmp_path / LOCK_NAME).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SpecError, match=r"mcp\.lock"):
        read_lock(tmp_path)


def test_a_reference_inside_the_schema_and_a_property_of_that_name():
    schema = {
        "type": "object",
        "$defs": {"path": {"type": "string"}},
        "properties": {"path": {"$ref": "#/$defs/path"}, "$ref": {"type": "string"}},
    }
    assert problem_in("read", Definition(input_schema=schema)) == ""


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "not json",
        '{"version": 1}',
        '{"version": 2, "servers": {}}',
        '{"version": 1, "servers": {"s": {"t": {"unknown": 1}}}}',
        '{"version": 1, "servers": {"s": {"t": {"description": 1}}}}',
        '{"version": 1, "servers": {"s": {"t": {"input_schema": []}}}}',
        '{"version": 1, "servers": {"s": []}}',
        "[" * 100_000,
    ],
)
def test_a_broken_file(tmp_path, text):
    (tmp_path / LOCK_NAME).write_text(text, encoding="utf-8")
    with pytest.raises(SpecError, match="texo mcp trust"):
        read_lock(tmp_path)
