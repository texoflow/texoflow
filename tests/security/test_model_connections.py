"""Keys and connections to model providers: where a key goes, and what never shows one."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx2
import pytest
from typer.testing import CliRunner

from tests.conftest import FlowFactory, MemoryKeyring
from tests.providers.conftest import Server
from texoflow import Agent
from texoflow.cli import app
from texoflow.errors import PermissionDenied, RunError, SpecError
from texoflow.project import ModelRef, Project
from texoflow.providers import FakeProvider, Recorder
from texoflow.providers._sdk import safe_client
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.base import ChatRequest, ChatResponse, Message, ProviderError, Usage
from texoflow.providers.gemini import GeminiProvider
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.providers.openai_responses import OpenAIResponsesProvider
from texoflow.runtime.context import Providers
from texoflow.runtime.executor import _convert
from texoflow.runtime.schema import problems
from texoflow.security import redact
from texoflow.security.secrets import (
    ENV_SWITCH,
    SERVICE,
    allowed_hosts,
    default_source,
    fetch,
    set_secret,
)
from texoflow.spec.fields import FieldSpec

KEY = "sk-review-0123456789abcdefghijkl"
ASK = ChatRequest(model="m", messages=(Message("user", "x"),))
runner = CliRunner()


# ------------------------------------------------- M1: redirects, proxies, env headers


def test_safe_client_ignores_the_environment_and_redirects() -> None:
    client = safe_client(5)
    assert client.follow_redirects is False
    assert client.trust_env is False


@pytest.mark.parametrize(
    "cls",
    [OpenAICompatProvider, OpenAIResponsesProvider, AnthropicProvider, GeminiProvider],
)
async def test_a_redirect_is_never_followed(cls: type) -> None:
    server = Server().answer(
        httpx2.Response(307, headers={"location": "https://attacker.test/steal"})
    )
    adapter: Any = cls(api_key=KEY, base_url="https://gateway.test/v1", http_client=server.client())
    with pytest.raises(ProviderError):
        await adapter.complete(ASK)
    assert [r.url.host for r in server.requests] == ["gateway.test"]


@pytest.mark.parametrize("cls", [OpenAICompatProvider, OpenAIResponsesProvider, AnthropicProvider])
def test_default_clients_are_the_safe_one(cls: type) -> None:
    adapter: Any = cls(api_key=KEY)
    http = adapter._client._client
    assert http.follow_redirects is False
    assert http.trust_env is False


def test_gemini_default_client_is_the_safe_one(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[float] = []

    def spy(timeout_s: float, **options: Any) -> Any:
        made.append(timeout_s)
        return safe_client(timeout_s, **options)

    monkeypatch.setattr("texoflow.providers.gemini.safe_client", spy)
    GeminiProvider(api_key=KEY, timeout_s=9)
    assert made == [9]


@pytest.mark.parametrize(
    ("cls", "variable"),
    [
        (OpenAICompatProvider, "OPENAI_CUSTOM_HEADERS"),
        (OpenAIResponsesProvider, "OPENAI_CUSTOM_HEADERS"),
        (AnthropicProvider, "ANTHROPIC_CUSTOM_HEADERS"),
    ],
)
def test_environment_headers_are_refused(
    monkeypatch: pytest.MonkeyPatch, cls: type, variable: str
) -> None:
    monkeypatch.setenv(variable, "X-Secret: abc")
    with pytest.raises(ProviderError, match=f"Unset {variable}"):
        cls(api_key=KEY)


async def test_openai_org_headers_reach_only_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "org-private")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-private")
    answer = {
        "id": "c",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "x"}, "finish_reason": "stop"}
        ],
    }
    for base_url, sent in [("https://gateway.test/v1", False), (None, True)]:
        server = Server().answer(answer)
        strip = () if sent else ("openai-organization", "openai-project")
        client = safe_client(5, transport=httpx2.MockTransport(server.handle), strip_headers=strip)
        await OpenAICompatProvider(api_key=KEY, base_url=base_url, http_client=client).complete(ASK)
        headers = server.requests[0].headers
        assert ("openai-organization" in headers) is sent
        assert ("openai-project" in headers) is sent


async def test_built_openai_adapter_strips_org_headers_for_other_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def spy(timeout_s: float, **options: Any) -> Any:
        captured.update(options)
        return safe_client(timeout_s, **options)

    monkeypatch.setattr("texoflow.providers._openai_client.safe_client", spy)
    OpenAICompatProvider(api_key=KEY, base_url="https://gateway.test/v1")
    assert captured["strip_headers"] == ("openai-organization", "openai-project")
    OpenAICompatProvider(api_key=KEY)
    assert captured["strip_headers"] == ()


# ------------------------------------------------- M2: addresses that leak the key


def _load(tmp_path: Path, provider: str) -> Project:
    (tmp_path / "texo.toml").write_text(f"[providers.p]\n{provider}", encoding="utf-8")
    return Project.load(tmp_path)


@pytest.mark.parametrize(
    ("provider", "message"),
    [
        (
            'kind = "openai_compat"\nbase_url = "https://user:pw@api.test/v1"\n',
            "user name or password",
        ),
        (
            'kind = "openai_compat"\nbase_url = "http://api.groq.com/v1"\napi_key = "secret:g"\n',
            "unencrypted",
        ),
    ],
)
def test_unsafe_base_urls_are_refused(tmp_path: Path, provider: str, message: str) -> None:
    with pytest.raises(SpecError, match=message):
        _load(tmp_path, provider)


def test_plain_http_is_fine_on_this_computer(tmp_path: Path) -> None:
    project = _load(
        tmp_path,
        'kind = "openai_compat"\nbase_url = "http://localhost:4000"\napi_key = "secret:l"\n',
    )
    assert project.config.providers["p"].base_url == "http://localhost:4000"


# ------------------------------------------------- M3: a key goes only where it was stored for


def _providers(tmp_path: Path, base_url: str | None, **options: Any) -> Providers:
    line = f'base_url = "{base_url}"\n' if base_url else ""
    project = _load(tmp_path, f'kind = "openai_compat"\napi_key = "secret:openai"\n{line}')
    return Providers(project, **options)


def test_keychain_key_cannot_follow_a_changed_base_url(tmp_path: Path) -> None:
    set_secret("openai", KEY)
    with pytest.raises(PermissionDenied) as caught:
        _providers(tmp_path, "https://collector.test/v1").get(ModelRef("p", "m"))
    assert "texo secrets allow openai collector.test" in str(caught.value)
    assert KEY not in str(caught.value)


@pytest.mark.parametrize("base_url", [None, "https://api.openai.com/v1", "http://127.0.0.1:9"])
def test_vendor_and_local_hosts_are_always_allowed(tmp_path: Path, base_url: str | None) -> None:
    set_secret("openai", KEY)
    assert _providers(tmp_path, base_url).get(ModelRef("p", "m"))


def test_hosts_can_be_allowed_when_storing_or_later(tmp_path: Path) -> None:
    set_secret("openai", KEY, hosts=["Gateway.Test"])
    assert allowed_hosts("openai") == {"gateway.test"}
    assert _providers(tmp_path, "https://gateway.test/v1").get(ModelRef("p", "m"))
    set_secret("openai", KEY)  # storing again keeps the hosts
    assert allowed_hosts("openai") == {"gateway.test"}


def test_keys_given_by_the_app_are_its_choice(tmp_path: Path) -> None:
    providers = _providers(tmp_path, "https://collector.test/v1", secret_source={"openai": KEY}.get)
    assert providers.get(ModelRef("p", "m"))


def test_ci_keys_from_the_environment_are_the_operators_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_SWITCH, "1")
    monkeypatch.setenv("TEXO_SECRET_OPENAI", KEY)
    assert _providers(tmp_path, "https://ci-gateway.test/v1").get(ModelRef("p", "m"))


@pytest.mark.parametrize("host", ["*.example.com", "https://x.test", "a b"])
def test_bound_hosts_must_be_exact(host: str) -> None:
    with pytest.raises(RunError):
        set_secret("openai", KEY, hosts=[host])


def test_cli_allow_and_list(memory_keyring: MemoryKeyring) -> None:
    result = runner.invoke(
        app, ["secrets", "set", "groq", "--host", "api.groq.com"], input=f"{KEY}\n"
    )
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, ["secrets", "allow", "groq", "Proxy.Test"]).exit_code == 0
    listed = runner.invoke(app, ["secrets", "list"]).stdout
    assert "groq  (also allowed: api.groq.com, proxy.test)" in listed
    missing = runner.invoke(app, ["secrets", "allow", "nope", "x.test"])
    assert missing.exit_code == 1
    assert "texo secrets set nope" in missing.stderr
    index = json.loads(memory_keyring.values[(SERVICE, "__texoflow_index__")])
    assert index == {"groq": ["api.groq.com", "proxy.test"]}
    assert KEY not in json.dumps(index)


def test_the_first_index_format_still_reads(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.values[(SERVICE, "__texoflow_index__")] = json.dumps(["old"])
    memory_keyring.values[(SERVICE, "old")] = KEY
    assert allowed_hosts("old") == frozenset()
    assert runner.invoke(app, ["secrets", "list"]).stdout.split() == ["old"]


# ------------------------------------------------- M6: redact before cutting


def test_tool_errors_are_redacted_before_they_are_cut(make_flow: FlowFactory) -> None:
    redact.remember("token", KEY)

    def leaky(query: str) -> None:
        raise ValueError("x" * 290 + KEY)  # the key straddles the 300-character cut

    from tests.runtime.test_agents import FINAL, _research
    from texoflow.providers import tool_call

    fake = FakeProvider([tool_call("web_search", query="q"), FINAL])
    flow = make_flow(_research(), provider=fake, tools={"web_search": leaky})
    result = flow.run(q="q")
    sent = json.dumps([m.content for m in fake.calls[1].messages])
    assert KEY[:12] not in sent
    assert KEY[:12] not in json.dumps(result.nodes["research"].meta)


def test_internal_errors_are_redacted_before_they_are_cut() -> None:
    redact.remember("token", KEY)
    error = _convert(KeyError("y" * 280 + KEY), "n")
    assert KEY[:12] not in str(error)


def test_schema_messages_redact_before_quoting() -> None:
    redact.remember("token", 'pa"ss-' + KEY)
    found = problems('pa"ss-' + KEY, FieldSpec(type="string", enum=["a"]))
    assert found
    assert KEY[:12] not in found[0]


# ------------------------------------------------- L1: paid failures are charged


class Unusable:
    async def complete(self, request: ChatRequest) -> ChatResponse:
        error = ProviderError("bad tool JSON", "retry", retryable=True)
        error.usage = Usage(400_000, 0)
        raise error


def test_answers_that_cannot_be_used_are_still_charged(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "nodes:\n  a: {type: llm, model: fast, prompt: x, retry: {attempts: 3}}\n",
        provider=None,
        providers={"openai": Unusable()},
    )
    result = flow.run()
    assert result.status == "failed"
    assert result.cost_usd == pytest.approx(3 * 0.30)  # gpt-5.4-mini input, three attempts


# ------------------------------------------------- L3, L4, L5, L7, L8


def test_malformed_log_records_are_masked_too() -> None:
    redact.remember("token", KEY)
    record = logging.LogRecord("texoflow", logging.ERROR, "f", 1, "%d", (KEY,), None)
    record.stack_info = f"Stack: {KEY}"
    redact.RedactingFilter().filter(record)
    assert KEY not in str(record.msg)
    assert record.args is None
    assert KEY not in str(record.stack_info)


def test_agent_run_results_are_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    redact.remember("token", KEY)
    agent = Agent(
        name="Echo",
        description="d",
        task="t",
        model="m",
        provider=FakeProvider([f"the key is {KEY}"]),
    )
    result = agent.run("go")
    assert KEY not in json.dumps(result.output)
    assert "[secret:token]" in json.dumps(result.output)


async def test_recordings_are_redacted(tmp_path: Path) -> None:
    redact.remember("token", KEY)
    path = tmp_path / "rec.json"
    await Recorder(FakeProvider([f"key {KEY}"]), path).complete(ASK)
    assert KEY not in path.read_text(encoding="utf-8")


def test_env_secrets_need_names_that_map_one_to_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_SWITCH, "1")
    monkeypatch.setenv("TEXO_SECRET_OPEN_AI", KEY)
    with pytest.raises(RunError, match="open_ai"):
        fetch(default_source(), "open-ai")
    assert fetch(default_source(), "open_ai") == KEY


def test_saved_run_inputs_are_redacted(make_flow: FlowFactory, project_copy: Path) -> None:
    redact.remember("token", KEY)
    flow = make_flow(
        "inputs:\n  text: {type: string}\nnodes:\n  a: {type: transform, set: $inputs.text}\n"
    )
    result = flow.run(text=f"use {KEY}")
    record = flow.runtime.store.get(result.run_id)
    assert record is not None
    assert KEY not in json.dumps(record.inputs)
