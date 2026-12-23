"""Checking a workflow of 200 steps stays far below what a person notices."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from texoflow.compile import compile_document
from texoflow.project import Project
from texoflow.spec import load_flow

LIMIT_S = 0.3
STEPS = 200


def chain() -> str:
    lines = ["version: 1", "name: big", "inputs: {ticket: {type: string}}", "nodes:"]
    for i in range(STEPS):
        ref = f"$n{i - 1}.text" if i else "$inputs.ticket"
        lines.append(f"  n{i}: {{type: llm, model: fast, prompt: 'Step {i}', input: {ref}}}")
    lines += ["edges:", *(f"  - [n{i}, n{i + 1}]" for i in range(STEPS - 1))]
    return "\n".join([*lines, "permissions: {secrets: [openai]}"])


def wide() -> str:
    middle = range(STEPS - 2)
    lines = ["version: 1", "name: big", "inputs: {ticket: {type: string}}", "nodes:"]
    lines += ["  first: {type: parallel}", "  last: {type: merge}"]
    lines += [f"  n{i}: {{type: agent, agent: researcher, input: $inputs.ticket}}" for i in middle]
    lines += ["edges:", *(f"  - [first, n{i}]\n  - [n{i}, last]" for i in middle)]
    return "\n".join([*lines, "permissions: {secrets: [openai]}"])


@pytest.mark.parametrize("text", [chain(), wide()], ids=["chain", "wide"])
def test_200_steps_compile_quickly(text: str, tmp_path: Path) -> None:
    project = Project.load(Path(__file__).parents[1] / "fixtures" / "project")
    path = tmp_path / "big.flow.yaml"
    path.write_text(text, encoding="utf-8")
    document = load_flow(path)
    assert len(document.model.nodes) == STEPS
    times = []
    for _ in range(5):
        # The best of five, in processor time: other programs on the computer do not count.
        started = time.process_time()
        result = compile_document(document, project)
        times.append(time.process_time() - started)
        assert result.ok, [d.render() for d in result.diagnostics]
    assert min(times) < LIMIT_S
