"""``texo schema`` prints a JSON Schema and nothing else."""

from __future__ import annotations

import json

import pytest

from tests.cli.conftest import Texo


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("flow", {"version", "name", "nodes", "edges"}),
        ("agent", {"version", "id", "task", "model"}),
        ("test", {"version", "flow", "cases"}),
        ("project", {"providers", "models", "tools", "limits"}),
    ],
)
def test_each_kind_of_file_has_a_schema(texo: Texo, kind: str, fields: set[str]) -> None:
    result = texo("schema", kind)  # needs no project
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.isascii()
    schema = json.loads(result.stdout)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert fields <= set(schema["properties"])
    assert schema["additionalProperties"] is False  # an editor marks a misspelled field


def test_the_schema_of_a_workflow_is_the_default(texo: Texo) -> None:
    assert texo("schema").stdout == texo("schema", "flow").stdout


def test_an_unknown_kind_says_which_there_are(texo: Texo) -> None:
    result = texo("schema", "recording")
    assert result.exit_code == 1
    assert result.stdout == ""  # texo schema recording > file leaves no half-written schema
    assert "There is no schema for 'recording'" in result.stderr
    assert "Use flow, agent, test, or project" in result.stderr
