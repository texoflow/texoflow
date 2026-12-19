"""Provider settings in texo.toml: keys by reference only, sane addresses, timeouts and prices."""

from __future__ import annotations

from pathlib import Path

import pytest

from texoflow.errors import SpecError
from texoflow.project import Project

KEY = "sk-proj-0123456789abcdefghijklmnop"


def load(tmp_path: Path, text: str) -> Project:
    (tmp_path / "texo.toml").write_text(text, encoding="utf-8")
    return Project.load(tmp_path)


def problems(tmp_path: Path, text: str) -> str:
    with pytest.raises(SpecError) as caught:
        load(tmp_path, text)
    return str(caught.value)


def test_full_provider_config(tmp_path: Path) -> None:
    project = load(
        tmp_path,
        """
[providers.claude]
kind = "anthropic"
api_key = "secret:anthropic"
timeout_s = 30

[providers.lan]
kind = "openai_compat"
base_url = "http://10.0.0.5:8000/v1"

[prices."lan:qwen"]
input = 0
output = 0.5
""",
    )
    claude = project.config.providers["claude"]
    assert (claude.secret, claude.timeout_s, claude.base_url) == ("anthropic", 30, None)
    assert project.config.providers["lan"].secret is None
    assert project.config.prices["lan:qwen"].output == 0.5


@pytest.mark.parametrize("kind", ["openai_compat", "anthropic", "gemini"])
def test_vendor_cloud_needs_a_key(tmp_path: Path, kind: str) -> None:
    text = problems(tmp_path, f'[providers.p]\nkind = "{kind}"\n')
    assert "needs api_key" in text
    assert "texo secrets set" in text


def test_keys_in_the_file_are_refused_without_being_repeated(tmp_path: Path) -> None:
    text = problems(tmp_path, f'[providers.p]\nkind = "openai_compat"\napi_key = "{KEY}"\n')
    assert "never hold the key" in text
    assert KEY not in text


@pytest.mark.parametrize("url", ["api.openai.com/v1", "ftp://x", "file:///etc/passwd"])
def test_base_url_must_be_a_web_address(tmp_path: Path, url: str) -> None:
    text = problems(tmp_path, f'[providers.p]\nkind = "openai_compat"\nbase_url = "{url}"\n')
    assert "base_url must be a full address" in text


@pytest.mark.parametrize("timeout", ["0", "-1", "3601"])
def test_timeout_bounds(tmp_path: Path, timeout: str) -> None:
    problems(
        tmp_path,
        f'[providers.p]\nkind = "openai_compat"\nbase_url = "http://localhost"\n'
        f"timeout_s = {timeout}\n",
    )


@pytest.mark.parametrize(
    "table",
    [
        '[prices."gpt-4.1"]\ninput = 1\noutput = 1\n',
        '[prices."a:b"]\ninput = -1\noutput = 1\n',
        '[prices."a:b"]\ninput = 1\noutput = 20000\n',
        '[prices."a:b"]\ninput = 1\n',
    ],
)
def test_bad_prices(tmp_path: Path, table: str) -> None:
    problems(tmp_path, table)
