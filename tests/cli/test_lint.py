"""``texo lint`` reports every problem, and fails closed on the trifecta."""

from __future__ import annotations

from pathlib import Path

from tests.cli.conftest import Texo

LEAKY = """\
version: 1
name: leaky
inputs:
  mail: {type: string, trust: untrusted, sensitivity: private}
nodes:
  summarise: {type: llm, model: fast, prompt: Summarise., input: $inputs.mail}
  post:
    type: http
    method: POST
    url: https://hooks.example.com/in
    body: {text: $summarise.text}
edges:
  - [summarise, post]
permissions:
  network: [hooks.example.com]
"""


def test_clean_project(texo: Texo, workdir: Path) -> None:
    texo("init")
    result = texo("lint")
    assert result.exit_code == 0
    assert "ok  1 workflow, 0 errors, 0 warnings" in result.stdout


def test_trifecta_fails_lint(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "leaky.flow.yaml").write_text(LEAKY, encoding="utf-8")
    result = texo("lint")
    assert result.exit_code == 1
    assert "HTTP node 'post' sends data out" in result.stdout
    assert "Fix: Add a human_approval node before 'post'" in result.stdout
    assert "failed  1 workflow, 1 error, 0 warnings" in result.stdout


def test_accepted_risk_is_a_warning(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    accepted = LEAKY + "accept_risk:\n  trifecta: Posts only to our own audited webhook.\n"
    (workdir / "workflows" / "leaky.flow.yaml").write_text(accepted, encoding="utf-8")
    result = texo("lint", "leaky")
    assert result.exit_code == 0
    assert "warning:" in result.stdout
    assert "1 warning" in result.stdout


def test_broken_yaml_reports_file_and_line(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "bad.flow.yaml").write_text(
        "version: 1\nname: bad\nnodes:\n  a: {type: llm, model: fast}\n", encoding="utf-8"
    )
    result = texo("lint")
    assert result.exit_code == 1
    assert "bad.flow.yaml:4" in result.stdout


def test_broken_agent_is_reported(texo: Texo, workdir: Path) -> None:
    texo("init")
    (workdir / "agents" / "x.agent.yaml").write_text("version: 1\nid: x\n", encoding="utf-8")
    result = texo("lint")
    assert result.exit_code == 1
    assert "x.agent.yaml" in result.stdout


def test_a_mistake_counts_once(texo: Texo, workdir: Path) -> None:
    # Every workflow meets the mistake in the agents that all of them share.
    texo("init", "--bare")
    text = "version: 1\nid: x\nname: X\ndescription: X.\ntask: X.\nmodel: fast\ncolour: teal\n"
    (workdir / "agents" / "x.agent.yaml").write_text(text, encoding="utf-8")
    for name in ("a", "b"):
        (workdir / "workflows" / f"{name}.flow.yaml").write_text(
            f"version: 1\nname: {name}\nnodes: {{s: {{type: transform, template: hi}}}}\n",
            encoding="utf-8",
        )
    result = texo("lint")
    assert result.exit_code == 1
    assert result.stdout.count("Unknown field 'colour'") == 1
    assert "failed  2 workflows, 1 error, 0 warnings" in result.stdout
