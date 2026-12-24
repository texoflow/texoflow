"""Every adapter satisfies the Provider protocol, is built from texo.toml, and fails clearly."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from texoflow.errors import RunError
from texoflow.project import ModelRef, Project
from texoflow.providers import FakeProvider, Provider, ProviderError
from texoflow.providers._sdk import safe_client
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.base import ChatRequest, Message
from texoflow.providers.gemini import GeminiProvider
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.runtime.context import Providers
from texoflow.security.secrets import set_secret

ADAPTERS: list[tuple[str, type, str, str]] = [
    ("openai_compat", OpenAICompatProvider, "openai", "openai"),
    ("anthropic", AnthropicProvider, "anthropic", "anthropic"),
    ("gemini", GeminiProvider, "gemini", "google.genai"),
]
KEY = "sk-test-protocol-0123456789abcdef"


@pytest.mark.parametrize(("kind", "cls", "extra", "module"), ADAPTERS)
def test_adapters_are_providers(kind: str, cls: type, extra: str, module: str) -> None:
    assert isinstance(cls(api_key="k"), Provider)
    assert isinstance(FakeProvider(), Provider)


@pytest.mark.parametrize(("kind", "cls", "extra", "module"), ADAPTERS)
def test_missing_extra_says_what_to_install(
    monkeypatch: pytest.MonkeyPatch, kind: str, cls: type, extra: str, module: str
) -> None:
    monkeypatch.setitem(sys.modules, module, None)  # makes 'import module' raise ImportError
    with pytest.raises(ProviderError) as caught:
        cls(api_key="k")
    assert f'pip install "texoflow[{extra}]"' in str(caught.value)
    assert kind in str(caught.value)


def _project(tmp_path: Path, kind: str) -> Project:
    (tmp_path / "texo.toml").write_text(
        f'[providers.main]\nkind = "{kind}"\napi_key = "secret:main"\ntimeout_s = 7\n',
        encoding="utf-8",
    )
    return Project.load(tmp_path)


@pytest.mark.parametrize(("kind", "cls", "extra", "module"), ADAPTERS)
def test_providers_builds_each_kind_with_the_stored_key(
    tmp_path: Path, kind: str, cls: type, extra: str, module: str
) -> None:
    set_secret("main", KEY.removeprefix("sk-"))  # shaped like nobody's key in particular
    providers = Providers(_project(tmp_path, kind))
    built = providers.get(ModelRef("main", "m"))
    assert isinstance(built, cls)
    assert providers.get(ModelRef("main", "other")) is built  # one client per provider
    assert KEY.removeprefix("sk-") not in repr(built) + repr(providers)


async def test_built_adapter_sends_the_key_and_honours_the_timeout(tmp_path: Path) -> None:
    set_secret("main", KEY)
    server = Server().answer(httpx2.ReadTimeout("slow"))
    providers = Providers(_project(tmp_path, "openai_compat"), http_client=server.client())
    adapter: Any = providers.get(ModelRef("main", "m"))
    assert adapter._client.timeout == 7
    with pytest.raises(ProviderError, match="timed out"):
        await adapter.complete(ChatRequest(model="m", messages=(Message("user", "x"),)))
    assert server.requests[0].headers["authorization"] == f"Bearer {KEY}"


def test_a_missing_key_says_how_to_store_it(tmp_path: Path) -> None:
    providers = Providers(_project(tmp_path, "anthropic"))
    with pytest.raises(RunError, match="texo secrets set main"):
        providers.get(ModelRef("main", "m"))


def test_unconfigured_provider_is_explained(tmp_path: Path) -> None:
    providers = Providers(_project(tmp_path, "gemini"))
    with pytest.raises(RunError, match=r"Add \[providers.nope\]"):
        providers.get(ModelRef("nope", "m"))


def test_given_providers_win_over_texo_toml(tmp_path: Path) -> None:
    fake = FakeProvider()
    providers = Providers(_project(tmp_path, "gemini"), providers={"main": fake})
    assert providers.get(ModelRef("main", "m")) is fake


@pytest.mark.parametrize("cls", [OpenAICompatProvider, AnthropicProvider, GeminiProvider])
async def test_aclose_closes_only_the_adapters_own_client(cls: type) -> None:
    own: Any = cls(api_key=None)
    client = own._owned
    assert not client.is_closed
    await own.aclose()
    assert client.is_closed

    supplied = safe_client(5)
    borrowed: Any = cls(api_key=None, http_client=supplied)
    await borrowed.aclose()
    assert not supplied.is_closed
    await supplied.aclose()
