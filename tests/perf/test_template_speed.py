"""A template is compiled once, however often it is filled in, and is measured anew each time."""

from __future__ import annotations

from typing import Any

import jinja2
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import RunError
from texoflow.runtime import templates
from texoflow.runtime.templates import render


def test_a_map_compiles_its_template_once(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled: list[str] = []
    compile_code = jinja2.Environment._compile

    def counted(self: jinja2.Environment, source: str, filename: str) -> Any:
        compiled.append(source)
        return compile_code(self, source, filename)

    monkeypatch.setattr(jinja2.Environment, "_compile", counted)
    flow = make_flow(
        """
        inputs: {names: {type: array}}
        nodes:
          each:
            type: map
            over: $inputs.names
            node: {type: transform, input: {name: $item}, template: 'Good day, {{ name | upper }}!'}
        """
    )
    names = [f"n{i}" for i in range(50)]
    result = flow.run(names=names).raise_for_status()
    assert len(compiled) == 1
    assert result.nodes["each"].output[49] == {"text": "Good day, N49!"}


def test_every_use_of_a_template_has_the_whole_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(templates, "MAX_TEMPLATE_WORK", 1_000)
    for _ in range(3):
        assert render("{{ text }}", {"text": "a" * 600}, "Template") == "a" * 600


def test_a_template_that_is_too_much_is_stopped_every_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(templates, "MAX_TEMPLATE_WORK", 1_000)
    render("{{ text }}{{ 'b' }}", {"text": "a"}, "Template")
    for _ in range(3):
        with pytest.raises(RunError, match="builds too much text"):
            render("{{ text }}{{ 'b' }}", {"text": "a" * 1_000}, "Template")


def test_constants_worked_out_while_compiling_count_every_time() -> None:
    template = "{{ 'word' }}"
    used = []
    for _ in range(3):
        sandbox = templates._sandbox()()
        assert "".join(sandbox.load(template).generate()) == "word"
        used.append(sandbox.meter.used)
    assert used[0] == used[1] == used[2] > 0
