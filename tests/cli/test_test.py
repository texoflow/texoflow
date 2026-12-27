"""``texo test`` runs *.test.yaml cases against recordings."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.spec.tests import FlowTests, matches


@pytest.fixture
def triage(texo: Texo, workdir: Path) -> Path:
    texo("init", "--template", "support_triage")
    return workdir


def test_template_tests_pass(texo: Texo, triage: Path) -> None:
    result = texo("test")
    assert result.exit_code == 0, result.stdout
    assert "ok  3 passed, 0 failed" in result.stdout
    assert "ok  support_triage > the reply waits for a person" in result.stdout


def test_a_wrong_expectation_fails(texo: Texo, triage: Path) -> None:
    tests = triage / "workflows" / "support_triage.test.yaml"
    tests.write_text(
        tests.read_text(encoding="utf-8").replace("{contains: refund}", "{contains: discount}"),
        encoding="utf-8",
    )
    result = texo("test", "support_triage")
    assert result.exit_code == 1
    assert "failed  support_triage > a billing ticket gets a refund reply" in result.stdout
    assert "expected {'contains': 'discount'}" in result.stdout


def test_missing_recording(texo: Texo, triage: Path) -> None:
    (triage / "workflows" / "support_triage.recording.json").unlink()
    result = texo("test")
    assert result.exit_code == 1
    assert "there is no recording support_triage.recording.json" in result.stdout
    assert "texo run support_triage --record" in result.stdout


ROUTES = """version: 1
name: routes
inputs: {n: {type: integer}}
outputs: {out: {from: $small.text}}
nodes:
  pick:
    type: branch
    cases: [{when: $inputs.n < 10, goto: small}]
    default: ask
  small: {type: transform, set: {text: small}}
  ask: {type: llm, model: fast, prompt: Say something., input: $inputs.n}
edges:
  - [pick, small]
  - [pick, ask]
"""


def test_a_workflow_that_asks_no_model_needs_no_recording(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    folder = workdir / "workflows"
    (folder / "routes.flow.yaml").write_text(ROUTES, encoding="utf-8")
    small = (
        "version: 1\ncases:\n  - {name: small, inputs: {n: 1}, expect: {outputs: {out: small}}}\n"
    )
    (folder / "routes.test.yaml").write_text(small, encoding="utf-8")
    result = texo("test")
    assert result.exit_code == 0, result.stdout
    assert "ok  routes > small" in result.stdout

    # A case that does ask one still needs it, even if it expects a failure.
    text = small + "  - {name: large, inputs: {n: 20}, expect: {status: failed}}\n"
    (folder / "routes.test.yaml").write_text(text, encoding="utf-8")
    result = texo("test")
    assert result.exit_code == 1
    assert "ok  routes > small" in result.stdout
    assert "failed  routes > large" in result.stdout
    assert "there is no recording routes.recording.json" in result.stdout
    assert "texo run routes --record workflows/routes.recording.json" in result.stdout
    assert "failed  1 passed, 1 failed" in result.stdout


def test_tests_are_found_by_their_workflow(texo: Texo, triage: Path) -> None:
    folder = triage / "workflows"
    text = (folder / "support_triage.test.yaml").read_text(encoding="utf-8")
    text = text.replace("version: 1\n", "version: 1\nflow: support_triage\n", 1)
    (folder / "refunds.test.yaml").write_text(text, encoding="utf-8")
    both = texo("test", "support_triage")
    assert both.exit_code == 0, both.stdout
    assert "ok  6 passed, 0 failed" in both.stdout
    assert "ok  3 passed, 0 failed" in texo("test", "refunds").stdout  # the file's name works too

    # A file that cannot be read may hold tests of this workflow: that is said.
    (folder / "z.test.yaml").write_text("cases: 3\n", encoding="utf-8")
    result = texo("test", "support_triage")
    assert result.exit_code == 0, result.stdout
    assert "z.test.yaml was left out" in result.stdout
    assert "ok  6 passed, 0 failed" in result.stdout
    assert texo("test", "nothing").exit_code == 1


def test_no_tests(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    result = texo("test")
    assert result.exit_code == 0
    assert "no tests found" in result.stdout


def test_matches() -> None:
    assert matches({"contains": "fun"}, "refund")
    assert not matches({"contains": "x"}, 5)
    assert matches({"a": 1}, {"a": 1})
    assert matches(3, 3)
    assert not matches("a", "b")


def test_recording_must_be_a_plain_file_name() -> None:
    with pytest.raises(ValueError, match="file name next to the test file"):
        FlowTests.model_validate(
            {"version": 1, "recording": "../../etc/x.json", "cases": [{"name": "c"}]}
        )


def test_tests_send_no_real_requests() -> None:
    # A test replays answers and never reaches the network.
    import httpx

    from texoflow.cli.commands import _no_network

    with httpx.Client(transport=_no_network()) as client, pytest.raises(httpx.ConnectError):
        client.get("https://example.com")
