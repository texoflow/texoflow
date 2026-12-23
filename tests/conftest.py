from __future__ import annotations

import os
import shutil
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from texoflow import Workflow, load
from texoflow.project import Project
from texoflow.providers import FakeProvider
from texoflow.security import redact

FIXTURE_PROJECT = Path(__file__).parent / "fixtures" / "project"
PUBLIC_ADDRESS = "93.184.216.34"


async def public_resolver(host: str, port: int) -> list[str]:
    """Every name is a public address: tests never touch real DNS."""
    return [PUBLIC_ADDRESS]


@pytest.fixture
def project() -> Project:
    """The read-only fixture project (texo.toml, agents, prompts)."""
    return Project.load(FIXTURE_PROJECT)


@pytest.fixture
def project_copy(tmp_path: Path) -> Path:
    """A writable copy of the fixture project."""
    target = tmp_path / "project"
    shutil.copytree(FIXTURE_PROJECT, target)
    return target


class MemoryKeyring(KeyringBackend):
    """A keychain that lives in memory: no test ever reads or writes the real one."""

    priority = 1  # type: ignore[assignment]  # keyring declares priority as a classproperty

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.values.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture(autouse=True)
def memory_keyring(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MemoryKeyring]:
    """Every test gets an empty in-memory keychain and a clean redaction registry.

    Live tests (marked ``live``) keep the real keychain: they use the owner's stored key.
    """
    if request.node.get_closest_marker("live"):
        yield MemoryKeyring()
        redact.forget_all()
        return
    monkeypatch.delenv("TEXO_ALLOW_ENV_SECRETS", raising=False)
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)
        redact.forget_all()


FlowFactory = Callable[..., Workflow]


@pytest.fixture
def make_flow(project_copy: Path) -> FlowFactory:
    """``make_flow(yaml_text, provider=..., **load_options)`` -> a loaded Workflow."""

    def build(text: str, name: str = "t", **options: Any) -> Workflow:
        path = project_copy / "workflows" / f"{name}.flow.yaml"
        body = textwrap.dedent(text).strip() + "\n"
        if not body.startswith("version:"):
            body = f"version: 1\nname: {name}\n" + body
        if "\npermissions:" not in body:
            # The fixture's models use the 'openai' provider, whose key is the 'openai' secret.
            body += "permissions:\n  secrets: [openai]\n"
        path.write_text(body, encoding="utf-8")
        options.setdefault("provider", FakeProvider())
        options.setdefault("resolver", public_resolver)
        return load(path, **options)

    return build


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """On GitHub, show each failure at its line, also to people who cannot open the log."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    stats = terminalreporter.stats
    for report in [*stats.get("failed", []), *stats.get("error", [])][:10]:  # GitHub shows ten
        path, line, _ = report.location
        text = f"{report.nodeid}\n{report.longreprtext[-1500:]}"
        for sign, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
            text = text.replace(sign, code)
        terminalreporter.write_line(
            f"::error file={Path(path).as_posix()},line={(line or 0) + 1}::{text}"
        )
