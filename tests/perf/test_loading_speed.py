"""Reading YAML is the slow part of loading a project, so it is not done more than needed."""

from __future__ import annotations

from typing import Any

import pytest
from ruamel.yaml.parser import Parser

from texoflow.errors import SpecError
from texoflow.spec import yamlio
from texoflow.spec.yamlio import parse_yaml


@pytest.fixture
def readings(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry for every time a YAML text is read from its start."""
    seen: list[int] = []
    start = Parser.parse_stream_start

    def counted(self: Any) -> Any:
        seen.append(1)
        return start(self)

    monkeypatch.setattr(Parser, "parse_stream_start", counted)
    return seen


def test_a_text_is_checked_and_loaded_in_one_reading(readings: list[int]) -> None:
    assert parse_yaml("a: [1, 2] # two\nb: {c: text}\n") == {"a": [1, 2], "b": {"c": "text"}}
    assert len(readings) == 1


def test_nothing_is_loaded_from_a_text_that_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Any] = []
    monkeypatch.setattr(
        yamlio._Constructor, "construct_document", lambda self, node: built.append(node)
    )
    for text in ("a: 1\nb: &x 2\n", "a: 1\nb: !!int 2\n", "a: 1\n---\nb: 2\n", "a: 1\nb: [\n"):
        with pytest.raises(SpecError):
            parse_yaml(text)
    assert built == []
