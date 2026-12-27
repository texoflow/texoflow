"""``texo lint`` reports every problem, and fails closed on the trifecta."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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


# ------------------------------------------------------------- --json


def as_json(texo: Texo, *names: str, code: int) -> dict[str, Any]:
    result = texo("lint", "--json", *names)
    assert result.exit_code == code
    assert result.stderr == ""
    data: dict[str, Any] = json.loads(result.stdout)
    assert set(data) == {"ok", "workflows", "errors", "warnings", "diagnostics"}
    assert data["ok"] is (code == 0)
    for problem in data["diagnostics"]:
        assert set(problem) == {"file", "line", "node", "severity", "code", "message", "fix"}
    return data


def test_json_of_a_clean_project(texo: Texo) -> None:
    texo("init")
    data = as_json(texo, code=0)
    assert (data["workflows"], data["errors"], data["warnings"]) == (1, 0, 0)
    assert data["diagnostics"] == []


def test_json_has_file_line_step_and_fix(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    file = workdir / "workflows" / "leaky.flow.yaml"
    file.write_text(LEAKY, encoding="utf-8")
    data = as_json(texo, code=1)
    (problem,) = data["diagnostics"]
    assert Path(problem["file"]) == file.resolve()
    assert problem["line"] == 7
    assert (problem["node"], problem["severity"], problem["code"]) == ("post", "error", "trifecta")
    assert "sends data out" in problem["message"]
    assert "human_approval" in problem["fix"]

    file.write_text(LEAKY + "accept_risk: {trifecta: Our own audited webhook.}\n", "utf-8")
    data = as_json(texo, "workflows/leaky.flow.yaml", code=0)
    (problem,) = data["diagnostics"]
    assert (data["warnings"], problem["severity"]) == (1, "warning")
    assert Path(problem["file"]) == file.resolve()  # also when the path was given from here


def test_json_when_the_project_cannot_be_loaded(texo: Texo, workdir: Path) -> None:
    (problem,) = as_json(texo, code=1)["diagnostics"]  # there is none
    assert (problem["file"], problem["line"], problem["code"]) == (None, None, "no_project")

    (workdir / "texo.toml").write_text("[models\n", encoding="utf-8")
    (problem,) = as_json(texo, code=1)["diagnostics"]
    assert problem["code"] == "toml_syntax"
    assert problem["file"].endswith("/texo.toml")

    (workdir / "texo.toml").write_text('[models]\nfast = "x"\n[a]\n[b]\n', encoding="utf-8")
    assert as_json(texo, code=1)["errors"] == 3


def test_json_for_a_workflow_that_is_not_there(texo: Texo) -> None:
    texo("init")
    (problem,) = as_json(texo, "helo", code=1)["diagnostics"]
    assert problem["code"] == "no_flow"
    assert "Workflows here: hello" in problem["fix"]


def test_json_when_something_unexpected_happens(
    texo: Texo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> None:
        raise ZeroDivisionError

    texo("init")
    monkeypatch.setattr("texoflow.cli.commands.flow_files", broken)
    (problem,) = as_json(texo, code=1)["diagnostics"]
    assert problem["code"] == "internal"
    assert "ZeroDivisionError" in problem["message"]


def test_json_holds_no_key_and_no_control_codes(texo: Texo, workdir: Path) -> None:
    key = "sk-proj-Zx9TESTONLYnotarealkey0000000000"
    texo("init", "--bare")
    (workdir / "workflows" / f"{key}.flow.yaml").write_text(
        f'version: 1\nname: "a\\e[2J"\n{key}: 1\nnodes: {{a: {{type: input}}}}\n', encoding="utf-8"
    )
    result = texo("lint", "--json")
    assert json.loads(result.stdout)["errors"] >= 2
    assert key not in result.stdout
    assert result.stdout.isascii()
    assert "\x1b" not in result.stdout
