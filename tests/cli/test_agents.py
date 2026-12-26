"""``texo agents new | list | try``."""

from __future__ import annotations

from pathlib import Path

from tests.cli.conftest import Texo
from texoflow import Agent
from texoflow.project import Project
from texoflow.providers import FakeProvider
from texoflow.providers.fake import Recorder


def test_new_then_list(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    result = texo(
        "agents", "new", "reviewer", "-d", "Reviews drafts for tone.", "--task", "Review."
    )
    assert result.exit_code == 0, result.stderr
    assert (workdir / "agents" / "reviewer.agent.yaml").is_file()
    agent = Project.load(workdir).agents()["reviewer"].model
    assert agent.name == "Reviewer"
    assert agent.description == "Reviews drafts for tone."
    listing = texo("agents", "list")
    assert "reviewer" in listing.stdout
    assert "Reviews drafts for tone." in listing.stdout


def test_new_refuses_to_overwrite(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    texo("agents", "new", "reviewer")
    again = texo("agents", "new", "reviewer")
    assert again.exit_code == 1
    assert "agents/reviewer.agent.yaml already exists." in again.stderr


def test_new_rejects_a_bad_id(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    result = texo("agents", "new", "../evil")
    assert result.exit_code == 1
    assert "must start with a letter" in result.stderr
    assert not any((workdir / "agents").iterdir())


def test_new_rejects_a_name_windows_keeps(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    result = texo("agents", "new", "con")
    assert result.exit_code == 1
    assert "Windows keeps the name 'con' for a device" in result.stderr
    assert "link" not in result.stderr
    assert not any((workdir / "agents").iterdir())


def test_list_when_there_are_none(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    assert "No agents yet" in texo("agents", "list").stdout


def test_try_with_a_recording(texo: Texo, workdir: Path) -> None:
    texo("init", "--template", "support_triage")
    recording = workdir / "billing.recording.json"
    project = Project.load(workdir)
    path = workdir / "agents" / "billing_agent.agent.yaml"
    agent = Agent.load(path, project=project)
    agent.provider = Recorder(FakeProvider(['{"reply": "Refund on its way."}']), recording)
    agent.run("Charged twice")
    result = texo("agents", "try", "billing_agent", "Charged twice", "--replay", str(recording))
    assert result.exit_code == 0, result.stderr
    assert "Refund on its way." in result.stdout
    assert "Billing agent" in result.stdout


def test_try_an_unknown_agent(texo: Texo, workdir: Path) -> None:
    texo("init", "--template", "support_triage")
    result = texo("agents", "try", "nobody", "hi")
    assert result.exit_code == 1
    assert "There is no agent 'nobody'." in result.stderr
    assert "billing_agent, tech_agent" in result.stderr
