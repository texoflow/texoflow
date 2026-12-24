"""Secrets come from the OS keychain (an in-memory one in tests), or env vars only when allowed."""

from __future__ import annotations

from pathlib import Path

import pytest
from keyring.errors import KeyringError
from typer.testing import CliRunner

from tests.conftest import MemoryKeyring
from texoflow.cli import app
from texoflow.errors import RunError
from texoflow.security import redact
from texoflow.security.secrets import (
    ENV_SWITCH,
    SERVICE,
    default_source,
    delete_secret,
    env_name,
    fetch,
    set_secret,
    source_from,
    stored_secrets,
)

KEY = "sk-test-planted-0123456789abcdef"
runner = CliRunner()


def test_set_list_and_delete(memory_keyring: MemoryKeyring) -> None:
    set_secret("openai", KEY)
    set_secret("anthropic", KEY + "x")
    assert memory_keyring.values[(SERVICE, "openai")] == KEY
    assert list(stored_secrets()) == ["anthropic", "openai"]
    assert delete_secret("openai") is True
    assert delete_secret("openai") is False
    assert list(stored_secrets()) == ["anthropic"]


def test_set_refuses_blank_or_padded_values() -> None:
    for value in ["", "  ", f" {KEY}", f"{KEY}\n"]:
        with pytest.raises(RunError, match="empty or has spaces"):
            set_secret("openai", value)


def test_a_key_given_as_the_name_is_refused_without_echoing_it() -> None:
    with pytest.raises(RunError) as caught:
        set_secret(KEY, "value-value")
    assert KEY not in str(caught.value)
    assert "looks like an API key" in str(caught.value)


def test_list_skips_names_whose_value_was_removed_elsewhere(memory_keyring: MemoryKeyring) -> None:
    set_secret("openai", KEY)
    del memory_keyring.values[(SERVICE, "openai")]
    assert stored_secrets() == {}


def test_missing_secret_says_how_to_store_it() -> None:
    with pytest.raises(RunError, match="texo secrets set openai"):
        fetch(default_source(), "openai")


def test_fetch_remembers_the_value_for_redaction() -> None:
    set_secret("openai", KEY)
    redact.forget_all()
    assert fetch(default_source(), "openai") == KEY
    assert redact.redact(f"key={KEY}") == "key=[secret:openai]"


def test_env_variables_are_ignored_unless_allowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(env_name("openai"), KEY)
    (tmp_path / ".env").write_text(f"{env_name('anthropic')}={KEY}\n", encoding="utf-8")
    source = default_source(tmp_path)
    assert source("openai") is None
    assert source("anthropic") is None

    monkeypatch.setenv(ENV_SWITCH, "1")
    assert source("openai") == KEY
    assert source("anthropic") == KEY
    assert env_name("my-key.v2") == "TEXO_SECRET_MY_KEY_V2"


def test_dotenv_values_are_not_expanded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ENV_SWITCH, "1")
    monkeypatch.setenv("HOME_SECRET", "leaked")
    (tmp_path / ".env").write_text(
        "# comment\nexport TEXO_SECRET_A=\"${HOME_SECRET}\"\nTEXO_SECRET_B='plain value'\n",
        encoding="utf-8",
    )
    source = default_source(tmp_path)
    assert source("a") == "${HOME_SECRET}"
    assert source("b") == "plain value"


def test_keychain_errors_are_explained_and_tolerated_in_ci(
    monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    def broken(service: str, name: str) -> str:
        raise KeyringError("no backend")

    monkeypatch.setattr(memory_keyring, "get_password", broken)
    with pytest.raises(RunError, match="TEXO_ALLOW_ENV_SECRETS=1"):
        default_source()("openai")
    monkeypatch.setenv(ENV_SWITCH, "1")
    assert default_source()("openai") is None


def test_mapping_and_function_sources() -> None:
    assert source_from({"a": "1"})("a") == "1"
    assert source_from(lambda name: name.upper())("a") == "A"


def test_cli_set_prompts_hidden_and_never_echoes(memory_keyring: MemoryKeyring) -> None:
    result = runner.invoke(app, ["secrets", "set", "openai"], input=f"{KEY}\n")
    assert result.exit_code == 0, result.output
    assert memory_keyring.values[(SERVICE, "openai")] == KEY
    assert KEY not in result.output
    assert "Stored 'openai'" in result.output

    listed = runner.invoke(app, ["secrets", "list"])
    assert listed.stdout.split() == ["openai"]
    assert KEY not in listed.output

    removed = runner.invoke(app, ["secrets", "rm", "openai"])
    assert "Removed 'openai'" in removed.stdout
    again = runner.invoke(app, ["secrets", "rm", "openai"])
    assert "No secret named 'openai'" in again.stdout
    assert "No secrets stored" in runner.invoke(app, ["secrets", "list"]).stdout


def test_cli_reports_errors_without_a_traceback() -> None:
    result = runner.invoke(app, ["secrets", "set", KEY], input="value-value\n")
    assert result.exit_code == 1
    assert KEY not in result.output
    assert "looks like an API key" in result.stderr
    assert result.exception is None or isinstance(result.exception, SystemExit)
