"""C-3: ``texo init && texo run --demo`` works in an empty folder with no API key."""

from __future__ import annotations

import json
from pathlib import Path

from tests.cli.conftest import Texo
from tests.conftest import MemoryKeyring
from texoflow.cli.scaffold import templates


def test_init_then_demo_with_no_key(
    texo: Texo, workdir: Path, memory_keyring: MemoryKeyring
) -> None:
    assert memory_keyring.values == {}  # nothing stored: the demo must not need a key
    init = texo("init")
    assert init.exit_code == 0, init.stderr
    demo = texo("run", "--demo", "--approve")
    assert demo.exit_code == 0, demo.stderr
    assert "completed  support_triage" in demo.stdout
    assert "reply: Hi Priya" in demo.stdout
    assert "no API key, no cost" in demo.stdout
    assert "$0.0000" in demo.stdout
    assert memory_keyring.values == {}


def test_demo_leaves_the_folder_untouched(texo: Texo, workdir: Path) -> None:
    assert texo("run", "--demo", "--approve").exit_code == 0
    assert list(workdir.iterdir()) == []


def test_demo_pauses_for_a_person_when_nobody_can_answer(texo: Texo) -> None:
    result = texo("run", "--demo")
    assert result.exit_code == 3
    assert "paused  support_triage" in result.stdout
    assert "Waiting for a person at 'approve': Send this reply to the customer?" in result.stdout
    assert "add --approve or --reject" in result.stdout


def test_demo_reject(texo: Texo) -> None:
    result = texo("run", "--demo", "--reject")
    assert result.exit_code == 1
    assert "rejected" in result.stdout


def test_demo_of_another_template(texo: Texo) -> None:
    result = texo("run", "--demo", "hello")
    assert result.exit_code == 0
    assert "completed  hello" in result.stdout
    assert "summary: Texo Flow runs AI-agent workflows" in result.stdout


def test_demo_json(texo: Texo) -> None:
    result = texo("run", "--demo", "hello", "--json")
    data = json.loads(result.stdout)
    assert data["status"] == "completed"
    assert data["outputs"]["summary"].startswith("Texo Flow runs")
    assert data["cost_usd"] == 0


def test_demo_of_an_unknown_template(texo: Texo) -> None:
    result = texo("run", "--demo", "nope")
    assert result.exit_code == 1
    assert "There is no template named 'nope'." in result.stderr
    assert ", ".join(templates()) in result.stderr
