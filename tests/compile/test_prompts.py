"""Mistakes in prompts are found before a run: templates, names, and keys typed into a file."""

from __future__ import annotations

from pathlib import Path

import pytest
from ruamel.yaml import YAML

from texoflow.compile import CompileResult, compile_flow
from texoflow.project import Project
from texoflow.spec import FlowSpec

KEY = "sk-" + "proj-" + "a1B2" * 8


def check(project: Project, nodes: str) -> CompileResult:
    text = (
        "version: 1\nname: t\npermissions: {secrets: [openai], network: [x.test]}\n"
        f"inputs: {{msg: {{type: string}}}}\nnodes:\n  a: {nodes}\n"
    )
    return compile_flow(FlowSpec.model_validate(YAML(typ="safe").load(text)), project)


def codes(result: CompileResult) -> list[str]:
    return [d.code for d in result.diagnostics]


@pytest.mark.parametrize("prompt", ["Is {{ msg }", "{% if %}", "{{ msg | nosuch }}"])
def test_a_prompt_that_cannot_be_filled_in(project: Project, prompt: str) -> None:
    result = check(project, f"{{type: llm, model: fast, prompt: '{prompt}', input: $inputs.msg}}")
    assert codes(result) == ["bad_template"]
    assert result.diagnostics[0].severity == "error"


def test_a_prompt_file_is_checked_too(project_copy: Path) -> None:
    (project_copy / "prompts" / "broken.md").write_text("{{ msg", encoding="utf-8")
    result = check(
        Project.load(project_copy), "{type: llm, model: fast, prompt: prompts/broken.md}"
    )
    assert codes(result) == ["bad_template"]


@pytest.mark.parametrize(
    "step",
    [
        "{type: llm, model: fast, prompt: '{{ msg }}', input: {txt: $inputs.msg}}",
        "{type: llm, model: fast, prompt: '{{ msg }}'}",
        "{type: transform, template: '{{ msg }}', input: {txt: $inputs.msg}}",
    ],
)
def test_a_name_the_input_does_not_have(project: Project, step: str) -> None:
    result = check(project, step)
    assert codes(result) == ["unknown_name"]
    assert result.plan is not None  # a warning: default() may ask for it on purpose


@pytest.mark.parametrize(
    "step",
    [
        "{type: llm, model: fast, prompt: '{{ msg }} {{ input }}', input: {msg: $inputs.msg}}",
        "{type: llm, model: fast, prompt: '{{ input }}', input: $inputs.msg}",
        "{type: llm, model: fast, prompt: '{% for i in range(3) %}{{ i }}{% endfor %}'}",
        "{type: transform, template: '{% set x = 1 %}{{ x }}{{ m | json }}', input: {m: 1}}",
        "{type: llm, model: fast, prompt: 'Use sk-learn-compatible-estimators here'}",
        "{type: llm, model: fast, prompt: 'A } brace and { another'}",
    ],
)
def test_prompts_without_a_mistake(project: Project, step: str) -> None:
    assert codes(check(project, step)) == []


@pytest.mark.parametrize(
    "step",
    [
        "{type: llm, model: fast, prompt: 'Use KEY'}",
        "{type: llm, model: fast, prompt: Hi, system: KEY}",
        "{type: http, method: GET, url: 'https://x.test/?k=KEY'}",
        "{type: http, method: GET, url: 'https://x.test/', query: {k: KEY}}",
        "{type: http, method: POST, url: 'https://x.test/', body: {k: KEY}}",
        "{type: human_approval, message: 'KEY'}",
    ],
)
def test_a_key_in_a_step_is_refused_and_never_shown(project: Project, step: str) -> None:
    result = check(project, step.replace("KEY", KEY))
    assert "key_in_file" in codes(result)
    assert result.errors
    assert KEY not in "".join(d.render() for d in result.diagnostics)


def test_a_key_in_a_prompt_file_is_refused(project_copy: Path) -> None:
    (project_copy / "prompts" / "k.md").write_text(f"Use {KEY}.", encoding="utf-8")
    result = check(Project.load(project_copy), "{type: llm, model: fast, prompt: prompts/k.md}")
    assert codes(result) == ["key_in_file"]


def test_a_problem_in_the_outputs_names_no_made_up_step(project: Project) -> None:
    text = (
        "version: 1\nname: t\npermissions: {secrets: [openai]}\n"
        "outputs: {reply: {type: string, from: $nope.text}}\n"
        "nodes:\n  a: {type: llm, model: fast, prompt: Hi}\n"
    )
    result = compile_flow(FlowSpec.model_validate(YAML(typ="safe").load(text)), project)
    assert result.errors
    assert "__outputs__" not in "".join(d.render() for d in result.diagnostics)
