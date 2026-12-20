"""C-1: ``texo test`` runs *.test.yaml cases against recordings."""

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
    # Phase 5 review M7: a test replays answers and never reaches the network.
    import httpx

    from texoflow.cli.commands import _no_network

    with httpx.Client(transport=_no_network()) as client, pytest.raises(httpx.ConnectError):
        client.get("https://example.com")
