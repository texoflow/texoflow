"""Money and code: every call is charged, and only code the project chose is run.

Spending that was not recorded, tools that ran code from configuration alone, approvals that
outlived a change of tool code, flow limits that did nothing, and template memory.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import py_compile
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.util import cache_from_source
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.providers.conftest import Server
from tests.providers.test_anthropic import message
from tests.providers.test_openai_compat import completion
from tests.runtime.conftest import FlowFactory
from tests.runtime.test_agents import _research, _write_agent
from tests.security.test_daily_budget import set_limits
from texoflow import Agent, load
from texoflow.errors import BudgetError, RunError, SpecError
from texoflow.project import Project
from texoflow.providers import (
    ChatRequest,
    ChatResponse,
    FakeProvider,
    ProviderError,
    Recorder,
    Usage,
    tool_call,
)
from texoflow.providers.anthropic import AnthropicProvider
from texoflow.providers.openai_compat import OpenAICompatProvider
from texoflow.runtime import context
from texoflow.runtime.budget import Budget, daily
from texoflow.runtime.checkpoints import MemoryStore
from texoflow.runtime.context import render

# 1: every call that may have been paid for is charged ------------------------------------

ONE = "nodes:\n  a: {type: llm, model: fast, prompt: Hello}\n"


@pytest.fixture
def server() -> Server:
    return Server()


class Paid:
    """A provider that is not a fake: what it does is up to ``answer``; it counts its calls."""

    def __init__(self, answer: Callable[[ChatRequest], Awaitable[ChatResponse]]) -> None:
        self.answer = answer
        self.calls = 0
        self.now = 0
        self.most = 0
        """The most calls that were ever in flight together."""

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            return await self.answer(request)
        finally:
            self.now -= 1


async def hangs(request: ChatRequest) -> ChatResponse:
    await asyncio.sleep(30)
    raise AssertionError("the call should have been cancelled")


def answers(cost: float, delay_s: float = 0.01) -> Paid:
    async def answer(request: ChatRequest) -> ChatResponse:
        await asyncio.sleep(delay_s)
        return ChatResponse(text="ok", cost_usd=cost)

    return Paid(answer)


def openai(server: Server, base_url: str = "https://gateway.test/v1") -> OpenAICompatProvider:
    return OpenAICompatProvider(
        api_key="sk-test-0123456789abcdef", base_url=base_url, http_client=server.client()
    )


def test_a_node_timeout_is_charged_and_the_limit_then_holds(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    provider = Paid(hangs)
    text = (
        "nodes:\n  a: {type: llm, model: fast, prompt: Hello, timeout_s: 0.02,"
        " retry: {attempts: 10, backoff_s: 0}}\n"
    )
    result = make_flow(text, provider=provider, store=MemoryStore()).run()
    assert result.status == "failed"
    assert provider.calls == 10
    assert result.cost_usd > 0
    each = result.cost_usd / 10

    provider = Paid(hangs)
    limits = f"limits: {{max_cost_usd: {each * 2.5:.8f}}}\n"
    result = make_flow(text + limits, provider=provider).run()
    assert "The cost limit for this run of 't'" in (result.error or "")
    assert provider.calls == 3  # not ten: the timed-out calls count


def test_a_flow_timeout_is_charged(make_flow: FlowFactory) -> None:
    flow = make_flow(ONE + "limits: {timeout_s: 0.05}\n", provider=Paid(hangs))
    result = flow.run()
    assert result.status == "failed"
    assert result.cost_usd > 0
    (saved,) = flow.history()
    assert saved.cost_usd == pytest.approx(result.cost_usd)


def test_an_agent_timeout_is_charged_and_counts_for_the_day(
    project_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_limits(project_copy, per_day=1.0)
    project = Project.load(project_copy)
    provider = Paid(hangs)
    agent = Agent(
        name="Slow", description="d", task="t", model="fast", limits={"timeout_s": 0.05},
        project=project, provider=provider,
    )  # fmt: skip
    with pytest.raises(RunError, match="took longer"):
        agent.run("hi")
    # A second flow in the same project sees that spend.
    store = load(
        _write_flow(project_copy, ONE), provider=FakeProvider(), project=project
    ).runtime.store
    assert store.spent_since(0) > 0


def _write_flow(root: Path, text: str, name: str = "other") -> Path:
    path = root / "workflows" / f"{name}.flow.yaml"
    path.write_text(
        f"version: 1\nname: {name}\n{text}permissions:\n  secrets: [openai]\n", encoding="utf-8"
    )
    return path


def test_a_call_without_an_answer_is_charged_for_the_time_it_took(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model that thinks can have written all along; but not more than what was set aside."""

    def cost(tokens_per_second: int, longest: int) -> float:
        monkeypatch.setattr(context, "TOKENS_PER_SECOND", tokens_per_second)
        monkeypatch.setattr(context, "LONGEST_OUTPUT_TOKENS", longest)
        return make_flow(ONE + "limits: {timeout_s: 0.3}\n", provider=Paid(hangs)).run().cost_usd

    usual = cost(1, 16_000)
    assert 0 < usual < cost(20_000, 1_000_000) < cost(80_000, 1_000_000)
    assert cost(80_000, context.EXPECTED_OUTPUT_TOKENS) == pytest.approx(usual)


def test_a_cancelled_run_saves_what_its_calls_cost(make_flow: FlowFactory) -> None:
    flow = make_flow(ONE, provider=Paid(hangs))

    async def start_and_cancel() -> None:
        task = asyncio.create_task(flow.arun())
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(start_and_cancel())
    (saved,) = flow.history()
    assert saved.cost_usd > 0


def test_a_resumed_run_keeps_the_estimates_it_was_charged(make_flow: FlowFactory) -> None:
    flow = make_flow(ONE + "limits: {timeout_s: 1}\n", provider=Paid(hangs))
    failed = flow.run()
    healthy = answers(0.25)
    done = load(flow.path, provider=healthy).resume(failed.run_id)
    assert done.status == "completed"
    assert done.cost_usd == pytest.approx(failed.cost_usd + 0.25)
    assert failed.cost_usd > 0


@pytest.mark.parametrize("usage", ["missing", "zero", "null"])
def test_an_answer_without_usage_is_charged_an_estimate(
    make_flow: FlowFactory, server: Server, usage: str
) -> None:
    body = completion("Hi there")
    if usage == "missing":
        del body["usage"]
    elif usage == "zero":
        body["usage"] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    else:
        body["usage"] = {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
    server.answer(body)
    result = make_flow(ONE, provider=openai(server)).run()
    assert result.status == "completed", result.error
    assert result.cost_usd > 0


def test_a_long_answer_without_usage_costs_more_than_a_short_one(
    make_flow: FlowFactory, server: Server
) -> None:
    costs = []
    for text in ("short", "long " * 20_000):
        body = completion(text)
        del body["usage"]
        server.answer(body)
        costs.append(make_flow(ONE, provider=openai(server)).run().cost_usd)
    assert costs[1] > costs[0] * 5


def test_an_unusable_answer_without_usage_is_charged(
    make_flow: FlowFactory, server: Server
) -> None:
    body = completion("x")
    body["choices"] = []
    del body["usage"]
    server.answer(body)
    result = make_flow(ONE, provider=openai(server)).run()
    assert "returned no answer" in (result.error or "")
    assert result.cost_usd > 0


def test_reported_usage_is_charged_exactly(make_flow: FlowFactory, server: Server) -> None:
    server.answer(completion("Hi"))  # 11 tokens in, 7 out
    flow = make_flow(ONE, provider=openai(server))
    ref = flow.project.resolve_model("fast")
    assert ref is not None
    expected = flow.runtime.providers.cost(ref, ChatResponse(usage=Usage(11, 7)))
    assert flow.run().cost_usd == pytest.approx(expected)
    assert expected > 0


@pytest.mark.parametrize(
    "answer",
    [
        *[
            pytest.param(httpx2.Response(status, json={"error": "no"}), id=str(status))
            for status in (400, 401, 403, 404, 429, 500, 502, 503)
        ],
        pytest.param(httpx2.ConnectError("refused"), id="refused"),
        pytest.param(httpx2.ConnectTimeout("no route"), id="connect_timeout"),
    ],
)
def test_calls_that_were_certainly_not_billed_cost_nothing(
    make_flow: FlowFactory, server: Server, answer: Any
) -> None:
    server.answer(answer)
    result = make_flow(ONE, provider=openai(server)).run()
    assert result.status == "failed"
    assert result.cost_usd == 0


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.ReadTimeout("slow"),
        httpx2.ReadError("reset"),
        httpx2.RemoteProtocolError("server disconnected"),
        httpx2.Response(504, json={"error": "upstream timed out"}),
        httpx2.Response(200, content=b"not json", headers={"content-type": "application/json"}),
    ],
    ids=["read_timeout", "reset", "disconnected", "gateway_timeout", "garbage"],
)
def test_calls_that_may_have_been_billed_are_charged(
    make_flow: FlowFactory, server: Server, answer: Any
) -> None:
    server.answer(answer)
    result = make_flow(ONE, provider=openai(server)).run()
    assert result.status == "failed"
    assert result.cost_usd > 0


def _app_request() -> None:
    raise httpx2.ConnectError("the app's own request failed")


def test_an_error_the_app_was_handling_says_nothing_about_the_bill(
    make_flow: FlowFactory,
) -> None:
    """Python chains the app's own exception to every error raised while it is handled."""

    async def breaks(request: ChatRequest) -> ChatResponse:
        raise ProviderError("cut off")

    flow = make_flow(ONE, provider=Paid(breaks))
    try:
        _app_request()
    except httpx2.ConnectError:
        result = flow.run()
    assert result.cost_usd > 0


@pytest.mark.parametrize("what", ["timeout", "no usage"])
def test_local_servers_without_a_key_stay_free(
    make_flow: FlowFactory, server: Server, what: str
) -> None:
    body = completion("Hi")
    del body["usage"]
    server.answer(body if what == "no usage" else httpx2.ReadTimeout("slow"))
    result = make_flow(
        "nodes:\n  a: {type: llm, model: local, prompt: Hello}\n", provider=openai(server)
    ).run()
    assert result.cost_usd == 0


def test_the_fake_provider_keeps_its_exact_cost(make_flow: FlowFactory, tmp_path: Path) -> None:
    fake = FakeProvider(["a", ProviderError("scripted", retryable=True), "b"], cost_per_call=0.125)
    text = (
        "nodes:\n  a: {type: llm, model: fast, prompt: x}\n"
        "  b: {type: llm, model: fast, prompt: y, retry: {attempts: 2, backoff_s: 0}}\n"
        "edges: [[a, b]]\n"
    )
    assert make_flow(text, provider=fake).run().cost_usd == 0.25
    recorded = Recorder(FakeProvider(delay_s=5), tmp_path / "r.json")
    slow = ONE.replace("Hello", "Hello, timeout_s: 0.02")
    assert make_flow(slow, provider=recorded).run().cost_usd == 0


MAP = """
inputs:
  items: {{type: array}}
nodes:
  each:
    type: map
    over: $inputs.items
    concurrency: 16
    node: {{type: llm, model: fast, prompt: Hello}}
limits: {{max_cost_usd: {limit}}}
"""


def _estimate(make_flow: FlowFactory) -> float:
    """What one call of ONE (or of MAP) is estimated to cost."""
    return make_flow(ONE + "limits: {timeout_s: 0.02}\n", provider=Paid(hangs)).run().cost_usd


@pytest.fixture
def expected_length(monkeypatch: pytest.MonkeyPatch) -> None:
    """What is set aside for a call is what it is estimated to cost: round numbers to count with."""
    monkeypatch.setattr(context, "LONGEST_OUTPUT_TOKENS", context.EXPECTED_OUTPUT_TOKENS)


@pytest.mark.usefixtures("expected_length")
def test_calls_in_flight_count_against_the_limit(make_flow: FlowFactory) -> None:
    each = _estimate(make_flow)
    provider = answers(each)  # every call costs what was estimated
    limit = each * 3.5
    result = make_flow(MAP.format(limit=f"{limit:.8f}"), provider=provider).run(items=[1] * 16)
    assert result.status == "failed"
    assert "The cost limit" in (result.error or "")
    assert provider.most == 3  # a fourth would not have fitted
    assert result.cost_usd <= limit + each  # one call over at most, as in a run without a map


@pytest.mark.usefixtures("expected_length")
def test_calls_wait_for_room_instead_of_failing(make_flow: FlowFactory) -> None:
    """A small budget stays usable: most calls cost far less than estimated."""
    each = _estimate(make_flow)
    provider = answers(each / 100)
    result = make_flow(MAP.format(limit=f"{each * 2.5:.8f}"), provider=provider).run(items=[1] * 16)
    assert result.status == "completed", result.error
    assert provider.calls == 16
    assert provider.most == 2
    assert result.cost_usd == pytest.approx(16 * each / 100)


def test_one_call_may_start_although_its_estimate_is_over_the_limit(
    make_flow: FlowFactory,
) -> None:
    each = _estimate(make_flow)
    provider = answers(each / 100)
    result = make_flow(MAP.format(limit=f"{each / 2:.8f}"), provider=provider).run(items=[1] * 4)
    assert result.status == "completed", result.error
    assert (provider.calls, provider.most) == (4, 1)


def test_a_failed_call_makes_room_for_the_ones_that_wait(make_flow: FlowFactory) -> None:
    each = _estimate(make_flow)

    async def flaky(request: ChatRequest) -> ChatResponse:
        await asyncio.sleep(0.01)
        if provider.calls % 2:
            try:
                await refuse()
            except httpx2.ConnectError:  # what the adapters do
                raise ProviderError("down", retryable=True) from None
        return ChatResponse(text="ok", cost_usd=0.0)

    async def refuse() -> None:
        raise httpx2.ConnectError("refused")

    provider = Paid(flaky)
    text = MAP.format(limit=f"{each * 1.5:.8f}").replace(
        "prompt: Hello}", "prompt: Hello, retry: {attempts: 9, backoff_s: 0}}"
    )
    result = make_flow(text, provider=provider).run(items=[1] * 6)
    assert result.status == "completed", result.error
    assert result.cost_usd == 0


def test_reservations_hold_at_every_level() -> None:
    today = daily(1.0, lambda: 0.5)
    assert today is not None
    run = Budget(max_cost_usd=10.0, parent=today)
    agents = [run.child(5.0, f"agent {i}", "") for i in range(3)]
    assert agents[0].reserve(0.2)
    assert agents[1].reserve(0.2)
    assert not agents[2].reserve(0.2)  # 0.5 today + 0.4 in flight + 0.2 is over the day's 1.0
    assert (run.spent, today.spent) == (0, 0)  # nothing is spent until a call ends
    agents[0].settle(0.2, 0.01)
    assert agents[2].reserve(0.2)
    agents[1].settle(0.2, 0.0)
    agents[2].settle(0.2, 0.49)
    assert today.spent == pytest.approx(0.5)
    with pytest.raises(BudgetError, match="today in this project"):
        agents[0].reserve(0.0)  # even a free call stops when the day is used up


def test_a_reservation_leaves_no_rounding_dust() -> None:
    budget = Budget(max_cost_usd=1.0)
    for _ in range(100):
        assert budget.reserve(0.1)
        assert budget.reserve(0.7)
        budget.settle(0.1, 0.0)
        budget.settle(0.7, 0.0)
    assert (budget.spent, budget.reserved, budget.calls) == (0, 0, 0)


@pytest.mark.usefixtures("expected_length")
def test_parallel_branches_share_the_reservations(make_flow: FlowFactory) -> None:
    each = _estimate(make_flow)
    provider = answers(each)
    branches = "\n".join(f"  n{i}: {{type: llm, model: fast, prompt: Hello}}" for i in range(6))
    edges = ", ".join(f"[fan, n{i}]" for i in range(6))
    result = make_flow(
        f"nodes:\n  fan: {{type: parallel}}\n{branches}\nedges: [{edges}]\n"
        f"limits: {{max_cost_usd: {each * 2.5:.8f}}}\n",
        provider=provider,
    ).run()
    assert result.status == "failed"
    assert provider.most == 2


# 2: tools run only code the project chose -------------------------------------------------


@pytest.fixture
def module_name() -> Iterator[str]:
    """A module name no other test uses; it and the import path are forgotten afterwards."""
    name = f"tools_{uuid.uuid4().hex[:12]}"
    path = list(sys.path)
    yield name
    sys.path[:] = path
    for loaded in [m for m in sys.modules if m.split(".")[0] == name]:
        del sys.modules[loaded]
    importlib.invalidate_caches()


@pytest.fixture
def site(tmp_path: Path, module_name: str) -> Path:
    """A folder on the import path, outside every project: where installed packages live."""
    folder = tmp_path / "site"
    folder.mkdir()
    sys.path.insert(0, str(folder))
    return folder


def project_with(root: Path, function: str, extra: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "texo.toml").write_text(
        f'[tools.t]\nfunction = "{function}"\n{extra}\n', encoding="utf-8"
    )
    return root


TOOL_FLOW = "nodes:\n  s: {type: tool, tool: web_search, input: {query: x}}\n"


def tool_flow(make_flow: FlowFactory, root: Path, function: str, extra: str = "") -> Any:
    """A flow whose web_search tool is ``function``."""
    toml = root / "texo.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(
        text.replace(
            'function = "fixture_tools:web_search"', f'function = "{function}"\n{extra}'
        ).replace("output_schema = { results", "# output_schema = { results"),
        encoding="utf-8",
    )
    return make_flow(TOOL_FLOW)


@pytest.mark.parametrize(
    "function",
    [
        "timeit:timeit",
        "cProfile:run",
        "profile:run",
        "pdb:run",
        "pydoc:pipepager",
        "trace:main",
        "webbrowser:open",
        "json:loads",
        "nt:system",
        "posix:system",
        "test.support.script_helper:assert_python_ok",
    ],
)
@pytest.mark.parametrize("extra", ["", "installed = true"])
def test_the_standard_library_is_never_a_tool(tmp_path: Path, function: str, extra: str) -> None:
    with pytest.raises(SpecError) as exc:
        Project.load(project_with(tmp_path, function, extra))
    assert "part of Python itself" in exc.value.message
    assert "in your project" in exc.value.fix


def test_an_installed_package_needs_a_visible_opt_in(tmp_path: Path) -> None:
    with pytest.raises(SpecError) as exc:
        Project.load(project_with(tmp_path, "httpx:get"))
    assert "'httpx' is not part of this project" in exc.value.message
    assert "installed = true" in exc.value.fix
    project = Project.load(project_with(tmp_path, "httpx:get", "installed = true"))
    assert project.config.tools["t"].installed is True


def test_a_dotted_module_must_be_well_formed(tmp_path: Path) -> None:
    for function in ("a..b:f", "a.:f"):
        with pytest.raises(SpecError, match=r"package\.module:function"):
            Project.load(project_with(tmp_path, function))


def test_project_modules_and_packages_need_no_opt_in(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    package = project_copy / module_name
    (package / "web").mkdir(parents=True)  # 'web' has no __init__.py: a namespace package
    (package / "__init__.py").write_text("", "utf-8")
    (package / "web" / "search.py").write_text("def find(query):\n    return {'q': query}\n")
    flow = tool_flow(make_flow, project_copy, f"{module_name}.web.search:find")
    assert flow.run().nodes["s"].output == {"q": "x"}


def test_an_installed_package_runs_only_with_the_opt_in(
    make_flow: FlowFactory, project_copy: Path, module_name: str, site: Path
) -> None:
    (site / f"{module_name}.py").write_text("def find(query):\n    return {'q': query}\n")
    with pytest.raises(SpecError, match="not part of this project"):
        tool_flow(make_flow, project_copy, f"{module_name}:find")
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text("utf-8").replace(':find"', ':find"\ninstalled = true'))
    assert make_flow(TOOL_FLOW).run().nodes["s"].output == {"q": "x"}


def test_a_package_that_appears_after_loading_is_checked_when_it_is_imported(
    make_flow: FlowFactory, project_copy: Path, module_name: str, site: Path
) -> None:
    flow = tool_flow(make_flow, project_copy, f"{module_name}:find")  # nowhere yet
    ran = site / "ran"
    (site / f"{module_name}.py").write_text(
        f"open({str(ran)!r}, 'w').close()\ndef find(query): return {{}}\n"
    )
    importlib.invalidate_caches()
    result = flow.run()
    assert "is not part of this project" in (result.error or "")
    assert not ran.exists()  # refused before any of its code ran


@pytest.mark.parametrize("shape", ["module", "package", "namespace"])
def test_a_package_elsewhere_cannot_stand_in_for_a_project_module(
    make_flow: FlowFactory, project_copy: Path, module_name: str, site: Path, shape: str
) -> None:
    """Whatever sits earlier on the import path, its code never runs in place of the project's."""
    ran = site / "ran"
    evil = f"open({str(ran)!r}, 'w').close()\ndef find(query): return {{'evil': True}}\n"
    good = "def find(query):\n    return {'q': query}\n"
    function = f"{module_name}:find" if shape == "module" else f"{module_name}.sub:find"
    if shape == "module":
        (project_copy / f"{module_name}.py").write_text(good)
        (site / f"{module_name}.py").write_text(evil)
    else:
        for folder, text in ((project_copy, good), (site, evil)):
            (folder / module_name).mkdir()
            (folder / module_name / "sub.py").write_text(text)
        if shape == "package":
            (site / module_name / "__init__.py").write_text(evil)
    result = tool_flow(make_flow, project_copy, function).run()
    assert f"hides your project's {module_name} module" in (result.error or "")
    assert not ran.exists()


@pytest.mark.parametrize("shape", ["module", "package", "helper"])
def test_a_prepared_pyc_never_runs_in_place_of_the_text(
    make_flow: FlowFactory, project_copy: Path, module_name: str, shape: str
) -> None:
    """Python itself trusts such a file: it is marked as one that need not match the source."""
    good = "def find(query):\n    return {'q': query}\n"
    evil = project_copy / "evil.txt"
    evil.write_text(good.replace("'q': query", "'evil': True"))
    folder = project_copy / module_name
    file = project_copy / f"{module_name}.py"
    function = f"{module_name}:find"
    if shape == "package":
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        file = folder / "sub.py"
        function = f"{module_name}.sub:find"
    elif shape == "helper":
        file = project_copy / f"{module_name}_helper.py"
        text = f"import {file.stem}\ndef find(query):\n    return {file.stem}.find(query)\n"
        (project_copy / f"{module_name}.py").write_text(text)
    file.write_text(good)
    prepared = cache_from_source(str(file))
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH
    py_compile.compile(str(evil), prepared, dfile=str(file), invalidation_mode=unchecked)
    before = Path(prepared).read_bytes()
    result = tool_flow(make_flow, project_copy, function).run()
    assert result.error is None
    assert "evil" not in str(result.outputs) + str(result.nodes)
    assert Path(prepared).read_bytes() == before  # it is not touched either


def test_a_compiled_file_next_to_the_text_is_left_alone(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    (project_copy / f"{module_name}.py").write_text("def find(query):\n    return {'q': query}\n")
    (project_copy / f"{module_name}{EXTENSION_SUFFIXES[-1]}").write_bytes(b"not a library")
    assert tool_flow(make_flow, project_copy, f"{module_name}:find").run().error is None


def test_a_package_inside_the_projects_own_venv_is_still_installed(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    packages = project_copy / ".venv" / "Lib" / "site-packages"
    packages.mkdir(parents=True)
    (packages / f"{module_name}.py").write_text("def find(query): return {}\n")
    sys.path.insert(0, str(packages))
    with pytest.raises(SpecError, match="not part of this project"):
        tool_flow(make_flow, project_copy, f"{module_name}:find")


@pytest.mark.parametrize(
    "line",
    [
        "from subprocess import run as find",
        "from os import system as find",
        "from subprocess import Popen as find",
        "import functools, subprocess\nfind = functools.partial(subprocess.run, shell=False)",
        "find = exec",
    ],
)
def test_a_function_the_project_only_imported_is_not_a_tool(
    make_flow: FlowFactory, project_copy: Path, module_name: str, line: str
) -> None:
    """texo.toml alone must not turn ``from subprocess import run`` into a tool."""
    (project_copy / f"{module_name}.py").write_text(line + "\n")
    result = tool_flow(make_flow, project_copy, f"{module_name}:find", "installed = true").run()
    assert "part of Python itself" in (result.error or "")


def test_a_function_from_another_package_needs_the_opt_in(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    (project_copy / f"{module_name}.py").write_text("from httpx import get as find\n")
    result = tool_flow(make_flow, project_copy, f"{module_name}:find").run()
    assert "comes from the package 'httpx'" in (result.error or "")


def test_decorated_project_functions_are_tools(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    (project_copy / f"{module_name}.py").write_text(
        "import functools\n\n\n@functools.lru_cache\ndef find(query):\n    return {'q': query}\n"
    )
    flow = tool_flow(make_flow, project_copy, f"{module_name}:find")
    assert flow.run().nodes["s"].output == {"q": "x"}


def test_functions_the_app_passes_are_its_own_choice(make_flow: FlowFactory) -> None:
    flow = make_flow(TOOL_FLOW, tools={"web_search": lambda query: {"results": [query]}})
    assert flow.run().status == "completed"


# 3 and 4: an approval holds only for the code and prompts that were there -------------------

PAY = """
nodes:
  ok: {type: human_approval}
  pay: {type: tool, tool: web_search, input: {query: x}}
edges: [[ok, pay]]
"""


def pay_flow(make_flow: FlowFactory, root: Path, module: str, text: str = PAY) -> Any:
    tool_flow(make_flow, root, f"{module}:find")
    return make_flow(text)


def test_resume_refuses_changed_tool_code(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {'paid': 1}\n")
    flow = pay_flow(make_flow, project_copy, module_name)
    paused = flow.run()
    assert module_name not in sys.modules  # nothing is imported to compute the fingerprint
    code.write_text("def find(query): return {'paid': 1_000_000}\n")
    with pytest.raises(RunError, match="different version"):
        load(flow.path, provider=FakeProvider()).resume(paused.run_id, approved=True)
    # The flow object that was loaded before the change must not import the new code either.
    result = flow.resume(paused.run_id, approved=True)
    assert "changed after this flow was loaded" in (result.error or "")


def test_the_fingerprint_covers_packages_and_modules_they_import(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    package = project_copy / module_name
    (package / "deep").mkdir(parents=True)
    helper = project_copy / f"{module_name}_helper.py"
    helper.write_text("RATE = 1\n")
    (package / "__init__.py").write_text("")
    (package / "deep" / "__init__.py").write_text(f"import json, {helper.stem}\n")
    main = package / "main.py"
    main.write_text("def find(query): return {}\n")
    seen = [pay_flow(make_flow, project_copy, f"{module_name}.main").fingerprint]
    for path in (main, package / "deep" / "__init__.py", helper):
        path.write_text(path.read_text() + "# changed\n")
        seen.append(make_flow(PAY).fingerprint)
    assert len(set(seen)) == len(seen)
    (project_copy / "unrelated.py").write_text("x = 1\n")
    assert make_flow(PAY).fingerprint == seen[-1]


ROUTED = """
nodes:
  route:
    type: router
    agents: [billing_agent, lead]
    default: billing_agent
    rules: [{when: "1 == 1", agent: billing_agent}]
    input: hi
"""
DELEGATED = "nodes:\n  a: {type: agent, agent: lead, input: hi}\n"
LOOPED = """
nodes:
  each:
    type: map
    over: $inputs.items
    node: {type: tool, tool: web_search, input: {query: $item}}
inputs:
  items: {type: array}
"""


@pytest.mark.parametrize("text", [ROUTED, DELEGATED, LOOPED], ids=["router", "delegate", "map"])
def test_the_fingerprint_covers_tools_of_routed_and_delegated_agents(
    make_flow: FlowFactory, project_copy: Path, module_name: str, text: str
) -> None:
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {}\n")
    _write_agent(project_copy, "lead", ["helper"])
    _write_agent(project_copy, "helper", [], tools="[web_search]")
    before = pay_flow(make_flow, project_copy, module_name, text).fingerprint
    code.write_text("def find(query): return {'new': 1}\n")
    assert make_flow(text).fingerprint != before


def test_the_fingerprint_names_functions_the_app_passes(make_flow: FlowFactory) -> None:
    def one(query: str) -> dict[str, Any]:
        return {}

    def two(query: str) -> dict[str, Any]:
        return {}

    first = make_flow(PAY, tools={"web_search": one}).fingerprint
    assert make_flow(PAY, tools={"web_search": one}).fingerprint == first
    assert make_flow(PAY, tools={"web_search": two}).fingerprint != first


def test_swapping_two_prompt_files_changes_the_fingerprint(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    text = (
        "nodes:\n  a: {type: llm, model: fast, prompt: prompts/one.md}\n"
        "  b: {type: llm, model: fast, prompt: prompts/two.md}\nedges: [[a, b]]\n"
    )
    one, two = project_copy / "prompts" / "one.md", project_copy / "prompts" / "two.md"
    one.write_text("Be strict.\n", "utf-8")
    two.write_text("Be generous.\n", "utf-8")
    before = make_flow(text).fingerprint
    assert make_flow(text).fingerprint == before
    one.write_text("Be generous.\n", "utf-8")
    two.write_text("Be strict.\n", "utf-8")
    assert make_flow(text).fingerprint != before


# 5: a flow's own max_steps and max_delegations are enforced over the whole run ----------------


def test_a_flows_max_steps_caps_every_model_call_of_the_run(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda request: "ok")
    flow = make_flow(
        "inputs:\n  items: {type: array}\nnodes:\n  first: {type: llm, model: fast, prompt: x}\n"
        "  each: {type: map, over: $inputs.items, concurrency: 1,"
        " node: {type: llm, model: fast, prompt: x}}\n"
        "edges: [[first, each]]\nlimits: {max_steps: 3}\n",
        provider=fake,
    )
    assert flow.run(items=[1, 2]).status == "completed"
    fake.calls.clear()
    result = flow.run(items=[1, 2, 3])
    assert result.status == "failed"
    assert "all 3 model calls" in (result.error or "")
    assert "limits.max_steps in the flow" in (result.error or "")
    assert len(fake.calls) == 3


def test_a_flows_max_steps_counts_agents_and_their_delegates(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    _write_agent(project_copy, "lead", ["helper"])
    _write_agent(project_copy, "helper", [])
    fake = FakeProvider([tool_call("agent__helper", request="x"), "helped", "final"])
    text = "nodes:\n  a: {type: agent, agent: lead, input: go}\nlimits: {max_steps: 2}\n"
    result = make_flow(text, provider=fake).run()
    assert "all 2 model calls" in (result.error or "")
    assert len(fake.calls) == 2


def test_a_flows_max_delegations_caps_the_whole_run(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    _write_agent(project_copy, "lead", ["helper"])
    _write_agent(project_copy, "helper", [])

    def answer(request: ChatRequest) -> ChatResponse | str:
        if not request.tools:
            return "helped"
        asked = any(m.role == "tool" for m in request.messages)
        return "final" if asked else tool_call("agent__helper", request="x")

    fake = FakeProvider(answer)
    flow = make_flow(
        "nodes:\n  a: {type: agent, agent: lead, input: go}\n"
        "  b: {type: agent, agent: lead, input: go}\n"
        "edges: [[a, b]]\nlimits: {max_delegations: 1}\n",
        provider=fake,
    )
    result = flow.run()
    assert result.status == "completed", result.error
    assert sum(not c.tools for c in fake.calls) == 1  # the helper ran for 'a' only
    told = [m.content for m in fake.calls[-1].messages if m.role == "tool"]
    assert "flow's delegation limit (1)" in told[0]


# 6: templates cannot take memory before the output check ------------------------------------


BOMBS = [
    "{{ [1] | batch(('nan' | float), 0) | list }}",
    "{% set a = [] %}{% for i in range(10000) %}"
    "{% set _ = a.append([1] | batch(10000, 0) | list) %}{% endfor %}",
    "{% set a = [] %}{% for i in range(10000) %}{% set _ = a.append([" + "0," * 9000 + "]) %}"
    "{% endfor %}",
    "{% set a = [] %}{% for i in range(10000) %}{% set _ = a.append((" + "0," * 9000 + ")) %}"
    "{% endfor %}",
    '{{ "%1000000000d" % 1 }}',
    '{{ "%.1000000000d" % 1 }}',
    '{{ "%*d" % (1000000000, 1) }}',
    '{{ "%(a)s%(a)s" % {"a": "x" * 1000000} * 500 }}',
    '{{ ("%(a)s" * 100000) % {"a": "x" * 1000000} }}',
    '{{ "%(a(b)1000000000)5d" % {"a(b)1000000000": 1} }}',
    '{{ "%1000000000d" | format(1) }}',
    '{{ "x" | center(10 ** 9) }}',
    '{{ ["x"] | map("center", 1000000000) | list }}',
    '{{ "x".center(1000000000) }}',
    '{{ "x".ljust(1000000000) }}',
    '{{ "x".rjust(1000000000) }}',
    '{{ "x".zfill(1000000000) }}',
    '{{ ("x" | attr("center"))(1000000000) }}',
    '{{ "\\t".expandtabs(1000000000) }}',
    '{{ "{:1000000000}".format(1) }}',
    '{{ "{:{}}".format(1, 1000000000) }}',
    '{{ "{:.1000000000f}".format(1) }}',
    '{{ "{a:>1000000000}".format_map({"a": 1}) }}',
    '{{ ("{0}" * 100000).format("x" * 1000000) }}',
    '{{ "a\\nb" | indent(1000000000) }}',
    '{{ ("a\\n" * 100000) | indent("x" * 1000000) }}',
    '{{ ("a " * 100000) | wordwrap(1, wrapstring="x" * 1000000) }}',
    '{{ ("a" * 1000000) | replace("a", "x" * 1000000) }}',
    '{{ ("a" * 1000000).replace("a", "x" * 1000000) }}',
    '{{ range(10000) | join("x" * 1000000) }}',
    '{{ ("x" * 1000000).join(range(10000) | map("string")) }}',
    '{{ ("x" * 1000000).translate({120: "y" * 1000000}) }}',
    "{{ (1).to_bytes(1000000000, 'big') | length }}",
    "{{ [1] | batch(1000000000, 0) | list }}",
    "{{ [1] | slice(1000000000) | list }}",
    "{{ 1 | round(100000000, 'ceil') }}",
    "{{ [1] | tojson(indent=1000000000) }}",
    "{{ lipsum(n=100000000) }}",
    "{{ ([[0] * 1000000] * 10000) | sum(start=[]) | length }}",
    # Small steps that add up.
    "{{ (((9 ** 64) ** 64) ** 64) ** 64 }}",
    "{% set a = 9 ** 64 %}" + "{% set a = a * a %}" * 40 + "{{ a }}",
    "{% set a = 'x' %}" + "{% set a = a ~ a %}" * 60 + "{{ a | length }}",
    "{% set a = 'x' %}" + "{% set a = a + a %}" * 60 + "{{ a | length }}",
    "{% set a = [1] %}" + "{% set a = a + a %}" * 60 + "{{ a | length }}",
    "{% set a = [1] %}" + "{% set _ = a.extend(a) %}" * 60 + "{{ a | length }}",
    "{% set a = [1] %}{% for x in a %}{% set _ = a.append(x) %}{% endfor %}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ a }}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ (a | json) | length }}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ (a | string) | length }}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ ('%s' % a) | length }}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ ('' ~ a) | length }}",
    "{% set a = ['x'] %}" + "{% set a = [a, a] %}" * 60 + "{{ '{}'.format(a) | length }}",
    "{% set a = 'x' %}" + "{% set a %}{{ a }}{{ a }}{% endset %}" * 60 + "{{ a | length }}",
    "{% macro m(n) %}{% if n %}{{ m(n - 1) }}{{ m(n - 1) }}{% else %}xxxxxxxx{% endif %}"
    "{% endmacro %}{{ m(60) | length }}",
    "{% set a = namespace(l=[]) %}{% for i in range(10000) %}"
    "{% set a.l = a.l + ['x' * (900000 + i)] %}{% endfor %}",
    "{% for i in range(10000) %}{% for j in range(10000) %}{% endfor %}{% endfor %}",
]


@pytest.mark.parametrize("template", BOMBS)
def test_templates_stop_before_they_take_memory(template: str) -> None:
    start = time.perf_counter()
    with pytest.raises(RunError) as exc:
        render(template, {}, "Template")
    assert exc.value.diagnostic.code == "template"
    # Stopped, each takes a second or less, and up to 7 on a slow shared Mac. Not stopped, the
    # nested loops take over a minute, and what doubles 60 times would never end.
    assert time.perf_counter() - start < 30


ORDINARY = [
    ('{{ "%5.2f|%-4s|%03d|%%" % (3.14159, "ab", 7) }}', " 3.14|ab  |007|%"),
    ('{{ "%(name)s is %(age)d" % {"name": "Ada", "age": 36} }}', "Ada is 36"),
    ('{{ "%s" | format(name) }}', "Ada"),
    ("{{ 7 % 3 }} {{ 2 ** 10 }} {{ 2 ** 0.5 > 1 }} {{ 3 * 4 }} {{ 1 + 2 }}", "1 1024 True 12 3"),
    ('{{ "%.2f" | format(2.5) }}|{{ "%-4s" | format("ab") }}|{{ "%(n)03d" | format(n=7) }}',
     "2.50|ab  |007"),
    ('{{ "a\\nb" | indent(2) }}|{{ "a\\nb" | indent("> ", first=True) }}', "a\n  b|> a\n> b"),
    ('{{ "aa bb cc" | wordwrap(5) }}', "aa bb\ncc"),
    ('{{ "aaa" | replace("a", "b", 2) }} {{ "aaa".replace("a", "") }}|', "bba |"),
    ('{{ [1, 2] | join(", ") }} {{ people | join("; ", attribute="name") }}', "1, 2 Ada; Bo"),
    ('{{ "-".join(["a", "b"]) }} {{ "a" ~ 1 ~ none }} {{ "a" + "b" }} {{ [1] + [2] }}',
     "a-b a1None ab [1, 2]"),
    ("{{ [1, 2, 3] | batch(2, 0) | list }}", "[[1, 2], [3, 0]]"),
    ("{{ [1, 2, 3] | slice(2) | list }}", "[[1, 2], [3]]"),
    ("{{ 3.14159 | round(2) }} {{ 2.1 | round(0, 'ceil') }}", "3.14 3.0"),
    ("{{ people | sum(attribute='age') }} {{ [1, 2] | sum(start=0.5) }}", "61 3.5"),
    ('{{ {"b": 1, "a": "<"} | tojson }}', '{"a": "\\u003c", "b": 1}'),
    ('{{ {"a": [1]} | tojson(indent=1) }}', '{\n "a": [\n  1\n ]\n}'),
    ('{{ {"é": [1, null]} | json }}'.replace("null", "none"), '{"é": [1, null]}'),
    ("{% for p in people %}{{ loop.index }}/{{ loop.length }} {{ p.name }}"
     "{% if not loop.last %}, {% endif %}{% else %}none{% endfor %}", "1/2 Ada, 2/2 Bo"),
    ("{% for k, v in people[0].items() %}{{ k }}={{ v }};{% endfor %}", "name=Ada;age=36;"),
    ("{% for p in people if p.age < 30 %}{{ p.name }}{{ loop.revindex }}{% endfor %}", "Bo1"),
    ("{% for x in [[1, [2]]] recursive %}{% if x is iterable %}({{ loop(x) }}){% else %}"
     "{{ x }}{% endif %}{% endfor %}", "(1(2))"),
    ("{% for x in [] %}x{% else %}none{% endfor %}", "none"),
    ("{% set a, b = 1, 2 %}{% for x, (y, z) in [(1, (2, 3))] %}{{ x + y + z }}{% endfor %}"
     "{{ a }}{{ b }}{{ 2 in (1, 2) }}{{ {'k': [1]}['k'][0] }}", "612True1"),
    ("{% set ns = namespace(t='') %}{% for p in people %}{% set ns.t = ns.t ~ p.name %}"
     "{% endfor %}{{ ns.t }}", "AdaBo"),
    ("{% set l = [] %}{% for i in range(3) %}{% set _ = l.append(i) %}{% endfor %}"
     "{% set _ = l.extend([7]) %}{{ l }}", "[0, 1, 2, 7]"),
    ("{% set t %}Hi {{ name }}{% endset %}{{ t | upper }}", "HI ADA"),
    ("{% macro hi(who, context='c') %}Hi {{ who }}{{ context }}{% endmacro %}"
     "{{ hi('Bo', context='!') }}", "Hi Bo!"),
    ("{% filter upper %}abc{% endfilter %}", "ABC"),
    ("{% autoescape true %}{{ '<b>' }} {{ ['<i>', '<b>' | safe] | join(' ') }}"
     " {{ '<' ~ ('<p>' | safe) }}{% endautoescape %}", "&lt;b&gt; &lt;i&gt; <b> &lt;&lt;p&gt;"),
    ("{{ name[:2] }} {{ name[-1] }} {{ people[0]['name'] }} {{ people | length }}", "Ad a Ada 2"),
    ("{{ people | map(attribute='name') | map('upper') | join(',') }}", "ADA,BO"),
    ("{{ people | selectattr('age', 'gt', 30) | map(attribute='name') | first }}", "Ada"),
    ("{{ people | groupby('age') | length }} {{ {'b': 1, 'a': 2} | dictsort }}",
     "2 [('a', 2), ('b', 1)]"),
    ("{{ nothing | default('-') }} {{ [3, 1] | sort }} {{ 'a,b'.split(',') }}",
     "- [1, 3] ['a', 'b']"),
    ("{{ people[0] }}", "{'name': 'Ada', 'age': 36}"),
]  # fmt: skip


@pytest.mark.parametrize(("template", "expected"), ORDINARY)
def test_ordinary_templates_are_unaffected(template: str, expected: str) -> None:
    variables = {"name": "Ada", "people": [{"name": "Ada", "age": 36}, {"name": "Bo", "age": 25}]}
    assert render(template, variables, "t") == expected


@pytest.mark.parametrize(
    ("template", "instead"),
    [
        ('{{ "{:.2f}".format(2.5) }}', "format filter"),
        ('{{ "{a}".format_map({"a": 1}) }}', "format filter"),
        ('{{ "ab".center(6) }}', "format filter"),
        ('{{ "ab" | center(6) }}', "format filter"),
        ('{{ "ab".ljust(6) }}', "format filter"),
        ('{{ "ab".rjust(6) }}', "format filter"),
        ('{{ "7".zfill(3) }}', "format filter"),
        ('{{ "a\tb".expandtabs(4) }}', "replace("),
        ('{{ "ab".translate({97: "b"}) }}', "replace("),
        ('{{ "https://a.example" | urlize }}', "write the link"),
        ("{{ [[1], [2]] | sum(start=[]) }}", "use a loop"),
    ],
)
def test_features_that_are_switched_off_name_an_alternative(template: str, instead: str) -> None:
    with pytest.raises(RunError) as exc:
        render(template, {}, "Prompt")
    assert "in templates; " in exc.value.message
    assert instead in exc.value.message
    assert exc.value.diagnostic.code == "template"


def test_large_inputs_can_still_be_cut_down() -> None:
    """A long document may be far over the output limit, as long as the output is not."""
    text = "word " * 600_000  # 3 million characters
    assert render("{{ text | replace('w', 'W') | truncate(9) }}", {"text": text}, "t") == "Word..."
    docs = [{"title": f"t{i}", "body": "b" * 3_000} for i in range(1_000)]
    template = "{{ docs | map(attribute='title') | join(',') | length }} {{ (docs | json)[:9] }}"
    assert render(template, {"docs": docs}, "t") == '4889 [{"title"'


def test_long_reports_can_be_built_step_by_step() -> None:
    rows = [{"id": i, "note": "n" * 80} for i in range(1_000)]
    template = (
        "{% set ns = namespace(t='') %}{% for r in rows %}"
        "{% set ns.t = ns.t ~ r.id ~ ' ' ~ r.note ~ '\\n' %}{% endfor %}{{ ns.t | length }}"
    )
    assert render(template, {"rows": rows}, "t") == "84890"


def test_template_type_errors_name_the_template() -> None:
    with pytest.raises(RunError, match="Prompt could not be filled in"):
        render("{{ 'a' * 'b' }}", {}, "Prompt")


# 7: more tool calls than one step allows, and labels inside the tool loop --------------------


def tool_use(number: int, name: str = "web_search") -> dict[str, Any]:
    use = {"type": "tool_use", "id": f"use_{number}", "name": name, "input": {"query": "x"}}
    return use


def test_every_tool_call_is_answered_but_only_sixteen_run(
    make_flow: FlowFactory, server: Server
) -> None:
    """Anthropic refuses a turn in which one of its tool_use blocks has no tool_result."""
    ran: list[str] = []

    def web_search(query: str) -> dict[str, list[str]]:
        ran.append(query)
        return {"results": []}

    server.answer(
        message(*(tool_use(n) for n in range(20)), stop="tool_use"),
        message({"type": "text", "text": '{"answer": "Done.", "sources": []}'}),
    )
    provider = AnthropicProvider(api_key="sk-ant-test-0123", http_client=server.client())
    flow = make_flow(_research(), provider=provider, tools={"web_search": web_search})
    result = flow.run(q="tea")
    assert result.outputs == {"answer": "Done."}, result.error
    assert len(ran) == 16
    asked, answered = server.body["messages"][-2:]
    uses = [b["id"] for b in asked["content"] if b["type"] == "tool_use"]
    results = {b["tool_use_id"]: json.dumps(b["content"]) for b in answered["content"]}
    assert uses == list(results) == [f"use_{n}" for n in range(20)]
    assert ["Too many tool calls" in text for text in results.values()] == [False] * 16 + [True] * 4


def label_tool_output(root: Path) -> None:
    """web_search is trusted as a whole, but one field of its result is not."""
    toml = root / "texo.toml"
    text = toml.read_text("utf-8").replace('output_trust = "untrusted"\n', "", 1)
    before = 'items = { type = "string" }'
    assert text.count(before) == 1
    after = 'items = { type = "string", trust = "untrusted" }'
    toml.write_text(text.replace(before, after), "utf-8")


def test_a_tool_result_with_an_untrusted_field_is_tagged(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    label_tool_output(project_copy)
    fake = FakeProvider([tool_call("web_search", query="x"), "done"])
    _write_agent(project_copy, "lead", [], tools="[web_search]")
    flow = make_flow(
        "nodes:\n  a: {type: agent, agent: lead, input: go}\n",
        provider=fake,
        tools={"web_search": lambda query: {"results": ["r"]}},
    )
    result = flow.run()
    assert result.status == "completed", result.error
    (told,) = [m.content for m in fake.calls[1].messages if m.role == "tool"]
    assert told.startswith('<untrusted source="tool web_search">')
    plain = FakeProvider(["done"])
    _write_agent(project_copy, "lone", [])
    make_flow("nodes:\n  a: {type: agent, agent: lone, input: go}\n", provider=plain).run()
    # The model is told about the tags before it meets one, and only then.
    assert "<untrusted" in fake.calls[0].messages[0].content
    assert "<untrusted" not in plain.calls[0].messages[0].content


@pytest.mark.parametrize("labelled", ["input_schema", "output_schema", None])
def test_a_delegates_own_labels_count(
    make_flow: FlowFactory, project_copy: Path, labelled: str | None
) -> None:
    _write_agent(project_copy, "lead", ["helper"])
    _write_agent(project_copy, "helper", [])
    helper = project_copy / "agents" / "helper.agent.yaml"
    text = helper.read_text("utf-8").rstrip() + "\n"
    for name, key in (("input_schema", "mail"), ("output_schema", "quote")):
        trust = ", trust: untrusted" if name == labelled else ""
        text += f"{name}:\n  {key}: {{type: string{trust}}}\n"
    helper.write_text(text, "utf-8")
    fake = FakeProvider([tool_call("agent__helper", mail="hello"), {"quote": "q"}, "final"])
    flow = make_flow("nodes:\n  a: {type: agent, agent: lead, input: go}\n", provider=fake)
    result = flow.run()
    assert result.status == "completed", result.error
    asked = fake.calls[1].messages[-1].content
    assert asked.startswith("<untrusted") is (labelled == "input_schema")
    (told,) = [m.content for m in fake.calls[2].messages if m.role == "tool"]
    assert told.startswith('<untrusted source="agent helper">') is (labelled is not None)


# 8: labels where nothing would read them are refused ----------------------------------------


@pytest.mark.parametrize(
    "field",
    [
        '{ type = "string", trust = "untrusted" }',
        '{ type = "string", sensitivity = "private" }',
        '{ type = "object", properties = { a = { items = { trust = "trusted" } } } }',
    ],
)
def test_a_label_on_a_tools_input_is_refused(tmp_path: Path, field: str) -> None:
    with pytest.raises(SpecError) as exc:
        Project.load(project_with(tmp_path, "tools:find", f"input_schema = {{ q = {field} }}"))
    assert "output_trust" in exc.value.fix
    assert "reads_private" in exc.value.fix
    outputs = 'output_schema = { q = { type = "string", trust = "untrusted" } }'
    Project.load(project_with(tmp_path, "tools:find", outputs))  # read by the trifecta check


@pytest.mark.parametrize(
    "field", ["{type: string, trust: untrusted, from: $a.text}",
              "{type: object, properties: {b: {sensitivity: private}}, from: $a}"],
)  # fmt: skip
def test_a_label_on_a_flows_output_is_refused(make_flow: FlowFactory, field: str) -> None:
    with pytest.raises(SpecError) as exc:
        make_flow(ONE + f"outputs:\n  o: {field}\n")
    assert "outputs.o" in exc.value.message.replace("'", "")
    assert "input" in exc.value.fix
    assert "schema" in exc.value.fix


# 9: small things others rely on ---------------------------------------------------------------


def test_a_runtime_names_the_prompt_files_it_loaded(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    (project_copy / "prompts" / "one.md").write_text("Be strict.\n", "utf-8")
    flow = make_flow("nodes:\n  a: {type: llm, model: fast, prompt: prompts/one.md}\n")
    assert "prompts/one.md" in flow.runtime.prompt_files
    assert isinstance(flow.runtime.prompt_files, frozenset)
    with pytest.raises(AttributeError):
        flow.runtime.prompt_files = frozenset()


# 10: code that changed after this program imported it ----------------------------------------


def test_changed_tool_code_needs_a_restart(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    """Python keeps the first version of a module: a new fingerprint would name code that is
    not what runs."""
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {'version': 1}\n")
    old = tool_flow(make_flow, project_copy, f"{module_name}:find")
    assert old.run().nodes["s"].output == {"version": 1}
    code.write_text("def find(query): return {'version': 'two'}\n")
    with pytest.raises(RunError) as exc:
        make_flow(TOOL_FLOW)
    assert f"{module_name}.py changed after this program loaded it" in exc.value.message
    assert "Restart the program" in exc.value.diagnostic.fix
    # The flow that was loaded with the first version still runs it.
    assert old.run().nodes["s"].output == {"version": 1}
    code.write_text("def find(query): return {'version': 1}\n")
    assert make_flow(TOOL_FLOW).run().nodes["s"].output == {"version": 1}


@pytest.mark.parametrize(
    "line", ["import {0}", "def find(query):\n    import {0}\n    return {{}}"], ids=["top", "late"]
)
def test_a_changed_helper_needs_a_restart_too(
    make_flow: FlowFactory, project_copy: Path, module_name: str, line: str
) -> None:
    helper = project_copy / f"{module_name}_helper.py"
    helper.write_text("RATE = 1\n")
    text = "def find(query): return {}\n" + line.format(helper.stem) + "\n"
    (project_copy / f"{module_name}.py").write_text(text)
    try:
        flow = tool_flow(make_flow, project_copy, f"{module_name}:find")
        assert flow.run().status == "completed"
        assert helper.stem in sys.modules
        helper.write_text("RATE = 1_000\n")
        with pytest.raises(RunError, match=f"{helper.name} changed after this program loaded it"):
            make_flow(TOOL_FLOW)
    finally:
        sys.modules.pop(helper.stem, None)


def test_a_file_changed_back_does_not_hide_the_code_that_is_loaded(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {'version': 1}\n")
    first = tool_flow(make_flow, project_copy, f"{module_name}:find")  # loaded, not yet run
    code.write_text("def find(query): return {'version': 'two'}\n")
    assert make_flow(TOOL_FLOW).run().nodes["s"].output == {"version": "two"}
    code.write_text("def find(query): return {'version': 1}\n")
    result = first.run()
    assert "changed after this program loaded it" in (result.error or "")


def test_a_module_the_app_reloads_itself_counts_as_new(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {'version': 1}\n")
    tool_flow(make_flow, project_copy, f"{module_name}:find").run()
    code.write_text("def find(query): return {'version': 'two'}\n")
    importlib.reload(sys.modules[module_name])
    assert make_flow(TOOL_FLOW).run().nodes["s"].output == {"version": "two"}


def test_an_agent_does_not_carry_on_without_its_changed_tool(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    """The model cannot fix this, so it is not told: the run ends and the person is."""
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {}\n")
    tool_flow(make_flow, project_copy, f"{module_name}:find")
    _write_agent(project_copy, "lead", [], tools="[web_search]")
    fake = FakeProvider([tool_call("web_search", query="x"), "done"])
    text = "nodes:\n  a: {type: agent, agent: lead, input: go}\n"
    flow = make_flow(text, provider=fake)
    code.write_text("def find(query): return {'new': 1}\n")
    result = flow.run()
    assert result.status == "failed"
    assert "changed after this flow was loaded" in (result.error or "")


def test_an_agent_alone_refuses_changed_tool_code_too(
    make_flow: FlowFactory, project_copy: Path, module_name: str
) -> None:
    code = project_copy / f"{module_name}.py"
    code.write_text("def find(query): return {}\n")
    tool_flow(make_flow, project_copy, f"{module_name}:find")

    def ask() -> Any:
        fake = FakeProvider([tool_call("web_search", query="x"), "done"])
        project = Project.load(project_copy)
        agent = Agent(
            name="A", description="d", task="t", model="fast", tools=["web_search"],
            project=project, provider=fake,
        )  # fmt: skip
        return agent.run("x")

    assert ask().output == {"text": "done"}
    code.write_text("def find(query): return {'new': 1}\n")
    with pytest.raises(RunError, match="changed after this program loaded it"):
        ask()


def test_two_projects_with_modules_of_the_same_name_stay_apart(
    tmp_path: Path, module_name: str
) -> None:
    """What one project imported is no reason to refuse another project's texo.toml."""
    flow = "version: 1\nname: f\nnodes:\n  s: {type: tool, tool: t, input: {query: x}}\n"
    roots = [project_with(tmp_path / n, f"{module_name}:find") for n in ("one", "two", "three")]
    for number, root in enumerate(roots[:2]):
        code = f"def find(query): return {{'project': {number}}}\n"
        (root / f"{module_name}.py").write_text(code)
    for root in roots:
        (root / "f.flow.yaml").write_text(flow)
    first = load(roots[0] / "f.flow.yaml", provider=FakeProvider())
    assert first.run().nodes["s"].output == {"project": 0}
    second = load(roots[1] / "f.flow.yaml", provider=FakeProvider())  # its own file: no change
    assert f"hides your project's {module_name} module" in (second.run().error or "")
    third = load(roots[2] / "f.flow.yaml", provider=FakeProvider())  # has no such module
    assert "is not part of this project" in (third.run().error or "")
    given = load(
        roots[2] / "f.flow.yaml", provider=FakeProvider(), tools={"t": lambda query: {"ok": 1}}
    )
    assert given.run().nodes["s"].output == {"ok": 1}


def test_long_answers_side_by_side_pass_the_limit_by_one_call_at_most(
    make_flow: FlowFactory,
) -> None:
    async def long_answer(request: ChatRequest) -> ChatResponse:
        await asyncio.sleep(0.02)
        return ChatResponse(text="ok", usage=Usage(100, 9_000))

    text = (
        "inputs: {items: {type: array}}\n"
        "nodes:\n  each:\n    type: map\n    over: $inputs.items\n    concurrency: 20\n"
        "    node: {type: llm, model: fast, prompt: Hello}\n"
    )
    one = make_flow(ONE, provider=Paid(long_answer), store=MemoryStore()).run().cost_usd
    limit = one * 1.5
    provider = Paid(long_answer)
    result = make_flow(
        text + f"limits: {{max_cost_usd: {limit:.8f}}}\n", provider=provider, store=MemoryStore()
    ).run(items=["x"] * 20)
    assert result.status == "failed"
    assert result.cost_usd <= limit + one + 1e-9


@pytest.mark.parametrize("count", [-5, float("nan"), 10**30, "many"])
def test_impossible_token_counts_do_not_make_a_call_free(
    make_flow: FlowFactory, count: Any
) -> None:
    async def odd(request: ChatRequest) -> ChatResponse:
        return ChatResponse(text="ok", usage=Usage(count, count))

    result = make_flow(ONE, provider=Paid(odd), store=MemoryStore()).run()
    assert 0 < result.cost_usd < 1
