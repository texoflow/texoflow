"""Permissions are enforced at call time, per flow and per agent; blocked calls are logged."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from tests.conftest import FlowFactory
from texoflow.errors import PermissionDenied
from texoflow.project import Project
from texoflow.providers import FakeProvider, tool_call
from texoflow.runtime.context import Event
from texoflow.security.permissions import Grant, path_matches
from texoflow.spec.common import Permissions
from texoflow.tools import ToolContext

BUILTINS = """
[tools.fetch_url]
function = "texoflow.tools:fetch_url"

[tools.read_file]
function = "texoflow.tools:read_file"

[tools.read_folder]
function = "texoflow.tools:read_folder"

[tools.write_file]
function = "texoflow.tools:write_file"

[tools.plain]
function = "x:plain"

[tools.labelled_reader]
function = "x:reader"
reads_private = true
"""


@pytest.fixture
def builtins(project_copy: Path) -> Path:
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + BUILTINS, encoding="utf-8")
    (project_copy / "data").mkdir()
    (project_copy / "data" / "notes.md").write_text("hello notes", encoding="utf-8")
    return project_copy


def tool_flow(tool: str, arguments: str, permissions: str) -> str:
    return f"""
nodes:
  call:
    type: tool
    tool: {tool}
    input: {arguments}
permissions:
{permissions}
"""


def ok_transport() -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, text="page"))


# ------------------------------------------------------------------ grant layers


def perms(**data: Any) -> Permissions:
    return Permissions.model_validate(data)


def test_empty_grant_allows_nothing() -> None:
    grant = Grant(())
    assert not grant.allows_host("example.com")
    with pytest.raises(PermissionDenied):
        grant.check_secret("x", node=None)
    assert not grant.allows_file("data/a.md", "read")
    assert not grant.private_network


def test_every_layer_must_allow() -> None:
    flow = perms(network=["a.example.com", "b.example.com"], secrets=["s", "t"])
    grant = Grant.of(flow).narrow(perms(network=["a.example.com"], secrets=["s"]), "agent 'x'")
    assert grant.allows_host("a.example.com")
    assert not grant.allows_host("b.example.com")
    grant.check_secret("s", node=None)
    with pytest.raises(PermissionDenied, match="agent 'x'"):
        grant.check_secret("t", node=None)


def test_an_agent_cannot_widen_the_flow() -> None:
    grant = Grant.of(perms(network=["a.example.com"])).narrow(
        perms(network=["a.example.com", "evil.example.net"], private_network=True), "agent 'x'"
    )
    assert not grant.allows_host("evil.example.net")
    assert not grant.private_network  # the flow did not allow it


def test_check_host_names_the_layer_that_refused(caplog: pytest.LogCaptureFixture) -> None:
    grant = Grant.of(perms(network=["a.example.com", "b.example.com"])).narrow(
        perms(network=["a.example.com"]), "agent 'helper'"
    )
    with caplog.at_level(logging.WARNING), pytest.raises(PermissionDenied) as info:
        grant.check_host("b.example.com", node="n", what="Tool 'x'")
    assert info.value.message == (
        "Tool 'x' may not reach b.example.com: it is not in the agent 'helper''s "
        "permissions.network."
    )
    assert "Add b.example.com to permissions.network of the agent 'helper'" in info.value.fix
    assert "blocked: Tool 'x' may not reach b.example.com" in caplog.text
    assert "(node 'n')" in caplog.text


def test_file_patterns() -> None:
    assert path_matches("data/a.md", ["data"])  # a folder grants its contents
    assert path_matches("data/sub/a.md", ["data/**"])
    assert path_matches("data/a.md", ["data/*.md"])
    assert not path_matches("data/sub/a.md", ["data/*.md"])  # * stays in one folder
    assert path_matches("data/a1.md", ["data/a?.md"])
    assert not path_matches("database/a.md", ["data"])
    assert not path_matches("other/a.md", ["data/**"])


@pytest.mark.parametrize("pattern", ["./data", "./data/", ".\\data", "././data", "./data/**"])
def test_a_pattern_may_start_at_the_project_folder(pattern: str) -> None:
    grant = Grant.of(perms(files={"read": [pattern]}))
    assert grant.allows_file("data/sub/a.md", "read")
    assert not grant.allows_file("database/a.md", "read")
    assert not grant.allows_file("a.md", "read")
    assert not grant.allows_file("data/a.md", "write")


def test_wildcards_after_the_project_folder_mean_the_same() -> None:
    assert path_matches("a.md", ["./*.md"])
    assert not path_matches("data/a.md", ["./*.md"])


@pytest.mark.parametrize("pattern", [".", "./"])
def test_the_project_folder_itself_is_all_that_is_ever_allowed(
    make_flow: FlowFactory, builtins: Path, pattern: str
) -> None:
    """The same as ``**``: run history and keys stay closed."""
    result = read_folder(make_flow, "data", f"['{pattern}']")
    assert "hello notes" in str(result.raise_for_status().nodes["call"].output)
    (builtins / ".texo" / "mine.md").write_text("earlier runs", encoding="utf-8")
    closed = tool_flow("read_file", "{path: .texo/mine.md}", f"  files: {{read: ['{pattern}']}}")
    blocked = make_flow(closed).run()
    assert blocked.status == "failed"
    assert "is never available to flows" in (blocked.error or "")


def test_write_permission_implies_read() -> None:
    grant = Grant.of(perms(files={"write": ["out"]}))
    assert grant.allows_file("out/a.md", "read")
    assert grant.allows_file("out/a.md", "write")
    assert not Grant.of(perms(files={"read": ["out"]})).allows_file("out/a.md", "write")


@pytest.mark.parametrize("pattern", ["/etc", "~/notes", "C:/data", "../outside", "data/../.."])
def test_file_patterns_must_stay_in_the_project(pattern: str) -> None:
    with pytest.raises(ValidationError, match="project"):
        perms(files={"read": [pattern]})


# ------------------------------------------------------------------ built-in tools


def test_builtin_labels_cannot_be_overridden(builtins: Path) -> None:
    toml = builtins / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'function = "texoflow.tools:fetch_url"',
            'function = "texoflow.tools:fetch_url"\noutput_trust = "trusted"\noutbound = false',
        ),
        encoding="utf-8",
    )
    config = Project.load(builtins).config.tools["fetch_url"]
    assert config.output_trust == "untrusted"
    assert config.outbound


def test_fetch_url_reaches_an_allowed_host(make_flow: FlowFactory, builtins: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="page")

    flow = make_flow(
        tool_flow(
            "fetch_url", "{url: 'https://docs.example.com/a'}", "  network: [docs.example.com]"
        ),
        http_transport=httpx.MockTransport(handler),
    )
    output = flow.run().raise_for_status().nodes["call"].output
    assert output == {"status": 200, "text": "page"}
    assert seen[0].headers["host"] == "docs.example.com"


def test_fetch_url_is_blocked_for_other_hosts(make_flow: FlowFactory, builtins: Path) -> None:
    events: list[Event] = []
    flow = make_flow(
        tool_flow(
            "fetch_url", "{url: 'https://evil.example.net/x'}", "  network: [docs.example.com]"
        ),
        http_transport=ok_transport(),
        on_event=events.append,
    )
    result = flow.run()
    assert result.status == "failed"
    assert "may not reach evil.example.net" in (result.error or "")
    kinds = [e.kind for e in events if e.node == "call"]
    assert "permission_denied" in kinds
    assert kinds.index("permission_denied") < kinds.index("node_failed")


def test_a_tools_request_keeps_the_query_in_its_address(
    make_flow: FlowFactory, builtins: Path
) -> None:
    async def read_url(url: str, texo: ToolContext) -> Any:
        return await texo.fetch(url, params={"q": "x"})

    def handler(request: httpx.Request) -> httpx.Response:
        body = b'\xef\xbb\xbf{"asked": "' + request.url.raw_path + b'"}'  # with a byte order mark
        return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})

    flow = make_flow(
        tool_flow(
            "read_url", "{url: 'https://docs.example.com/a?v=2'}", "  network: [docs.example.com]"
        ),
        tools={"read_url": read_url},
        http_transport=httpx.MockTransport(handler),
    )
    output = flow.run().raise_for_status().nodes["call"].output
    assert output["json"] == {"asked": "/a?v=2&q=x"}


def test_read_file_inside_the_grant(make_flow: FlowFactory, builtins: Path) -> None:
    flow = make_flow(tool_flow("read_file", "{path: data/notes.md}", "  files: {read: [data]}"))
    output = flow.run().raise_for_status().nodes["call"].output
    assert output == {"path": "data/notes.md", "text": "hello notes"}


def test_read_file_outside_the_grant(make_flow: FlowFactory, builtins: Path) -> None:
    flow = make_flow(
        tool_flow("read_file", "{path: agents/writer.agent.yaml}", "  files: {read: [data]}")
    )
    result = flow.run()
    assert result.status == "failed"
    assert "The flow may not read 'agents/writer.agent.yaml'" in (result.error or "")


def read_folder(make_flow: FlowFactory, folder: str, allowed: str = "[data]") -> Any:
    return make_flow(
        tool_flow("read_folder", f"{{folder: {folder}}}", f"  files: {{read: {allowed}}}")
    ).run()


def test_read_folder_gives_only_text_files_the_flow_may_read(
    make_flow: FlowFactory, builtins: Path
) -> None:
    data = builtins / "data"
    (data / "deep").mkdir()
    (data / "deep" / "more.TXT").write_text("more", encoding="utf-8")
    (data / "photo.png").write_bytes(b"x")
    (data / ".env.md").write_text("KEY=1", encoding="utf-8")
    (data / "private.md").write_text("not for this flow", encoding="utf-8")
    result = read_folder(make_flow, "data", "[data/notes.md, data/deep]").raise_for_status()
    assert result.nodes["call"].output == {
        "files": [
            {"path": "data/deep/more.TXT", "text": "more"},
            {"path": "data/notes.md", "text": "hello notes"},
        ],
        "left_out": 0,
    }


def test_read_folder_counts_what_does_not_fit(
    make_flow: FlowFactory, builtins: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (builtins / "data" / "big.md").write_text("x" * 50, encoding="utf-8")
    (builtins / "data" / "small.md").write_text("ok", encoding="utf-8")
    monkeypatch.setattr("texoflow.tools.MAX_FOLDER_BYTES", 20)
    output = read_folder(make_flow, "data").raise_for_status().nodes["call"].output
    assert [f["path"] for f in output["files"]] == ["data/notes.md", "data/small.md"]
    assert output["left_out"] == 1


@pytest.mark.parametrize(
    ("folder", "problem"),
    [
        ("agents", "The flow may not read 'agents/"),
        ("../elsewhere", "is outside the project folder"),
        ("nowhere", "Folder 'nowhere' does not exist"),
    ],
)
def test_read_folder_refusals_say_why(
    make_flow: FlowFactory, builtins: Path, folder: str, problem: str
) -> None:
    (builtins / "agents" / "readme.md").write_text("agents", encoding="utf-8")
    result = read_folder(make_flow, folder)
    assert result.status == "failed"
    assert problem in (result.error or "")


def test_read_folder_does_not_follow_a_linked_folder(
    make_flow: FlowFactory, builtins: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.md").write_text("secret", encoding="utf-8")
    link = builtins / "data" / "link"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    output = read_folder(make_flow, "data").raise_for_status().nodes["call"].output
    assert [f["path"] for f in output["files"]] == ["data/notes.md"]


def test_write_file_needs_write_permission(make_flow: FlowFactory, builtins: Path) -> None:
    denied = make_flow(
        tool_flow("write_file", "{path: data/out.md, text: hi}", "  files: {read: [data]}")
    ).run()
    assert denied.status == "failed"
    assert not (builtins / "data" / "out.md").exists()
    allowed = make_flow(
        tool_flow("write_file", "{path: data/out.md, text: hi}", "  files: {write: [data]}"),
        name="t2",
    ).run()
    allowed.raise_for_status()
    assert (builtins / "data" / "out.md").read_text(encoding="utf-8") == "hi"


def test_write_file_keeps_windows_line_ends_as_they_are(
    make_flow: FlowFactory, builtins: Path
) -> None:
    text = "one\r\ntwo\n\r\nthree"
    flow = make_flow(
        tool_flow(
            "write_file",
            f"{{path: data/out.md, text: {json.dumps(text)}}}",
            "  files: {write: [data]}",
        )
    )
    flow.run().raise_for_status()
    assert (builtins / "data" / "out.md").read_bytes() == text.encode()


def test_unlabelled_tool_may_not_read_files(make_flow: FlowFactory, builtins: Path) -> None:
    def plain(path: str, texo: ToolContext) -> str:
        return texo.read_text(path)

    flow = make_flow(
        tool_flow("plain", "{path: data/notes.md}", "  files: {read: [data]}"),
        tools={"plain": plain},
    )
    result = flow.run()
    assert result.status == "failed"
    assert "does not label it reads_private = true" in (result.error or "")


def test_labelled_tool_reads_with_context(make_flow: FlowFactory, builtins: Path) -> None:
    def reader(path: str, texo: ToolContext) -> str:
        return texo.read_text(path)

    flow = make_flow(
        tool_flow("labelled_reader", "{path: data/notes.md}", "  files: {read: [data]}"),
        tools={"labelled_reader": reader},
    )
    assert flow.run().raise_for_status().nodes["call"].output == "hello notes"


def test_unlabelled_tool_may_not_fetch(make_flow: FlowFactory, builtins: Path) -> None:
    def plain(url: str, texo: ToolContext) -> Any:
        return texo.fetch_sync(url)

    flow = make_flow(
        tool_flow("plain", "{url: 'https://docs.example.com'}", "  network: [docs.example.com]"),
        tools={"plain": plain},
        http_transport=ok_transport(),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "does not label it outbound = true" in (result.error or "")


def test_tool_secret_needs_permission(make_flow: FlowFactory, builtins: Path) -> None:
    def plain(texo: ToolContext) -> str:
        texo.secret("billing")
        return "used"

    flow = make_flow(
        tool_flow("plain", "{}", "  secrets: [openai]"),
        tools={"plain": plain},
        secrets={"billing": "sk-test-0000000000000000"},
    )
    result = flow.run()
    assert result.status == "failed"
    assert "Secret 'billing' is not declared by the flow." in (result.error or "")


def test_model_cannot_pass_the_context_argument(make_flow: FlowFactory, builtins: Path) -> None:
    def plain(texo: ToolContext) -> str:
        return "ran"

    flow = make_flow(
        tool_flow("plain", "{texo: forged}", "  secrets: [openai]"), tools={"plain": plain}
    )
    result = flow.run()
    assert result.status == "failed"
    assert "reserved for Texo Flow" in (result.error or "")


# ------------------------------------------------------------------ agents narrow the flow


AGENT_FLOW = """
nodes:
  research:
    type: agent
    agent: researcher
    input: {question: tea}
permissions:
  secrets: [openai]
  network: [docs.example.com, other.example.com]
"""


def test_agent_tools_get_the_agents_narrower_grant(make_flow: FlowFactory, builtins: Path) -> None:
    agent = builtins / "agents" / "researcher.agent.yaml"
    text = agent.read_text(encoding="utf-8")
    agent.write_text(
        text.replace(
            "tools: [web_search, read_url]", "tools: [web_search, read_url, fetch_url]"
        ).replace("network: [api.search.example.com]", "network: [docs.example.com]"),
        encoding="utf-8",
    )
    fake = FakeProvider(
        [
            tool_call("fetch_url", url="https://other.example.com/x"),
            tool_call("fetch_url", url="https://docs.example.com/x"),
            {"answer": "A.", "sources": ["s"]},
        ]
    )
    flow = make_flow(AGENT_FLOW, provider=fake, http_transport=ok_transport())
    result = flow.run().raise_for_status()
    calls = result.nodes["research"].meta["tool_calls"]
    assert [c["ok"] for c in calls] == [False, True]
    refused = next(m.content for m in fake.calls[1].messages if m.role == "tool")
    assert "may not reach other.example.com" in refused
    assert "agent 'Researcher'" in refused or "agent 'researcher'" in refused.lower()


def test_tool_may_not_read_a_model_providers_key(make_flow: FlowFactory, builtins: Path) -> None:
    # Model keys only ever go to their provider's host.
    def plain(texo: ToolContext) -> str:
        texo.secret("openai")
        return "used"

    flow = make_flow(
        tool_flow("plain", "{}", "  secrets: [openai]"),
        tools={"plain": plain},
        secrets={"openai": "sk-test-0000000000000000"},
    )
    result = flow.run()
    assert result.status == "failed"
    assert "a model provider's key" in (result.error or "")
