"""Tools that do something in the world: never twice by accident, never lost, never in the way."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import PUBLIC_ADDRESS, FlowFactory
from texoflow import RunError
from texoflow.providers import FakeProvider
from texoflow.providers.fake import tool_call
from texoflow.tools import ToolContext

TOOLS = """
[tools.pay]
function = "fixture_tools:pay"
[tools.bad]
function = "fixture_tools:bad"
"""


@pytest.fixture(autouse=True)
def tools(project_copy: Path) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + TOOLS, encoding="utf-8")


SIDE_BY_SIDE = "nodes: {pay: {type: tool, tool: pay}, bad: {type: tool, tool: bad}}\n"


def test_a_finished_step_is_saved_when_the_one_beside_it_fails(make_flow: FlowFactory) -> None:
    for number in range(20):  # which of two results is looked at first is chance
        calls: list[str] = []

        async def pay(calls: list[str] = calls) -> str:
            calls.append("pay")
            return "paid"

        async def bad(calls: list[str] = calls) -> str:
            calls.append("bad")
            if calls.count("bad") == 1:
                raise ValueError("no")
            return "ok"

        flow = make_flow(SIDE_BY_SIDE, f"t{number}", tools={"pay": pay, "bad": bad})
        failed = flow.run()
        assert failed.status == "failed"
        assert failed.nodes["pay"].status == "completed"
        assert flow.resume(failed.run_id).ok
        assert calls.count("pay") == 1


def test_a_tool_in_a_thread_may_end_before_the_run_fails(make_flow: FlowFactory) -> None:
    calls: list[str] = []

    def pay() -> str:
        time.sleep(0.2)
        calls.append("pay")
        return "paid"

    def bad() -> str:
        calls.append("bad")
        if calls.count("bad") == 1:
            raise ValueError("no")
        return "ok"

    flow = make_flow(SIDE_BY_SIDE, tools={"pay": pay, "bad": bad})
    failed = flow.run()
    assert failed.nodes["pay"].output == "paid"
    assert flow.resume(failed.run_id).ok
    assert calls == ["bad", "pay", "bad"]


@pytest.mark.parametrize(
    "extra", ["retry: {attempts: 3, backoff_s: 0}", "fallback_model: smart"], ids=["retry", "model"]
)
def test_an_agent_that_timed_out_during_a_tool_is_not_started_again(
    make_flow: FlowFactory, extra: str
) -> None:
    calls: list[int] = []

    def pay() -> str:
        calls.append(1)
        time.sleep(0.4)
        return "paid"

    flow = make_flow(
        f"""
        nodes:
          a:
            type: agent
            agent: {{name: A, description: d, task: t, model: fast, tools: [pay],
              limits: {{timeout_s: 0.1}}}}
            {extra}
        """,
        provider=FakeProvider(lambda _: tool_call("pay", {})),
        tools={"pay": pay},
    )
    assert flow.run().status == "failed"
    assert calls == [1]


def test_a_map_that_timed_out_during_a_tool_is_not_started_again(make_flow: FlowFactory) -> None:
    calls: list[int] = []

    def pay() -> None:
        calls.append(1)
        time.sleep(0.3)

    flow = make_flow(
        """
        inputs: {xs: {type: array}}
        nodes:
          m: {type: map, over: $inputs.xs, node: {type: tool, tool: pay}, timeout_s: 0.05,
            retry: {attempts: 3, backoff_s: 0}}
        """,
        tools={"pay": pay},
    )
    assert flow.run(xs=[1]).status == "failed"
    assert calls == [1]


def test_a_hanging_tool_does_not_hold_up_the_timeout(make_flow: FlowFactory) -> None:
    go_on = threading.Event()
    flow = make_flow(
        "nodes: {pay: {type: tool, tool: pay}}\nlimits: {timeout_s: 0.2}\n",
        tools={"pay": lambda: go_on.wait(10) and None},
    )
    start = time.perf_counter()
    try:
        result = flow.run()
        took = time.perf_counter() - start
    finally:
        go_on.set()
    assert "longer than the flow's timeout" in (result.error or "")
    assert took < 5


async def test_waiting_tools_leave_room_for_looking_up_names(
    make_flow: FlowFactory,
) -> None:
    # The event loop looks up names in its own threads. Tools must not take those.
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(2))

    async def resolver(host: str, port: int) -> list[str]:
        await loop.run_in_executor(None, time.sleep, 0.01)
        return [PUBLIC_ADDRESS]

    def read(url: str, texo: ToolContext) -> dict[str, Any]:
        return {"text": texo.fetch_sync(url)["text"]}

    flow = make_flow(
        """
        inputs: {urls: {type: array, items: {type: string}}}
        nodes:
          m: {type: map, over: $inputs.urls, concurrency: 8,
            node: {type: tool, tool: read_url, input: {url: $item}}}
        limits: {timeout_s: 8}
        permissions: {network: [api.example.com]}
        """,
        tools={"read_url": read},
        resolver=resolver,
        http_transport=httpx.MockTransport(lambda _: httpx.Response(200, text="ok")),
    )
    result = await flow.arun(urls=["https://api.example.com/"] * 8)
    assert result.ok, result.error


async def test_a_cancelled_run_can_be_resumed_at_once(make_flow: FlowFactory) -> None:
    calls: list[int] = []

    async def pay() -> str:
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(30)
        return "paid"

    events: list[str] = []
    flow = make_flow(
        "nodes: {pay: {type: tool, tool: pay}}\n",
        tools={"pay": pay},
        on_event=lambda event: events.append(event.kind),
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(flow.arun(), 0.2)
    assert events[-1] == "run_finished"
    (record,) = flow.history()
    assert record.status == "failed"
    assert "stopped" in (record.error or "")
    assert (await flow.aresume(record.run_id)).ok


@pytest.mark.parametrize("error", [asyncio.CancelledError(), SystemExit(1)])
@pytest.mark.parametrize("plain", [True, False])
def test_a_tool_cannot_end_the_program(
    make_flow: FlowFactory, error: BaseException, plain: bool
) -> None:
    def in_thread() -> None:
        raise error

    async def in_loop() -> None:
        raise error

    flow = make_flow(
        "nodes: {pay: {type: tool, tool: pay}}\n", tools={"pay": in_thread if plain else in_loop}
    )
    result = flow.run()
    assert result.status == "failed"
    assert result.nodes["pay"].status == "failed"


def test_a_failed_step_shows_what_it_took(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          a: {type: llm, model: fast, prompt: p, output_schema: {n: {type: integer}}}
        """,
        provider=FakeProvider(["no", "no"], cost_per_call=0.25),
    )
    node = flow.run().nodes["a"]
    assert (node.status, node.attempts, node.cost_usd) == ("failed", 1, 0.5)
    assert node.duration_s > 0


@pytest.mark.parametrize(
    "outside",
    [
        "m: {type: map, over: $inputs.xs, node: %s}",
        "m: {type: loop, max_rounds: 1, nodes: {n: %s}}",
    ],
    ids=["map", "loop"],
)
def test_the_fallback_model_works_inside_steps(make_flow: FlowFactory, outside: str) -> None:
    def answer(request: Any) -> str:
        if request.model == "gpt-4.1-mini":
            raise RunError("down", "wait")
        return "from the other model"

    step = "{type: llm, model: fast, prompt: p, fallback_model: %s}"
    text = f"inputs: {{xs: {{type: array}}}}\nnodes:\n  {outside % step}\n"
    flow = make_flow(text % "smart", provider=FakeProvider(answer))
    result = flow.run(xs=[1])
    assert result.ok, result.error
    assert "from the other model" in str(result.nodes["m"].output)
    with pytest.raises(Exception, match="nosuch"):
        make_flow(text % "nosuch", "u")


def test_an_approve_function_that_fails_is_named(make_flow: FlowFactory) -> None:
    def approve(_: object) -> bool:
        raise KeyError("user")

    flow = make_flow("nodes: {ok: {type: human_approval, input: 1}}\n")
    result = flow.run(approve=approve)
    assert result.status == "failed"
    assert "approve callback failed: KeyError" in (result.error or "")
    assert flow.resume(result.run_id, approve=lambda _: True).ok
