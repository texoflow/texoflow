"""Scheduling, retries, timeouts, fallback models, schema repair and budgets."""

from __future__ import annotations

import asyncio
import time

import pytest

from tests.runtime.conftest import FlowFactory
from texoflow.errors import CompileError
from texoflow.providers import ChatRequest, FakeProvider, ProviderError
from texoflow.providers.base import ChatResponse

ONE_LLM = """
inputs:
  q: {{type: string}}
outputs:
  answer: {{type: string, from: $ask.text}}
nodes:
  ask:
    type: llm
    model: fast
    prompt: Answer.
    input: $inputs.q
{extra}
"""


def _one_llm(extra: str = "") -> str:
    return ONE_LLM.format(extra="\n".join("    " + line for line in extra.splitlines()))


def test_independent_branches_run_at_the_same_time(make_flow: FlowFactory) -> None:
    # Each call waits until all three have started: run one after another, they would time out.
    everyone = asyncio.Barrier(3)

    class Together:
        async def complete(self, request: ChatRequest) -> ChatResponse:
            async with asyncio.timeout(20):
                await everyone.wait()
            return ChatResponse(text="ok")

    flow = make_flow(
        """
        nodes:
          fan: {type: parallel}
          a: {type: llm, model: fast, prompt: A}
          b: {type: llm, model: fast, prompt: B}
          c: {type: llm, model: fast, prompt: C}
        edges:
          - [fan, a]
          - [fan, b]
          - [fan, c]
        """,
        provider=Together(),
    )
    assert flow.run().status == "completed"


def test_retry_then_success(make_flow: FlowFactory) -> None:
    fake = FakeProvider([ProviderError("rate limited", retryable=True), "fine"])
    events: list[str] = []
    flow = make_flow(
        _one_llm("retry: {attempts: 3, backoff_s: 0}"),
        provider=fake,
        on_event=lambda e: events.append(e.kind),
    )
    result = flow.run(q="x")
    assert result.outputs == {"answer": "fine"}
    assert result.nodes["ask"].attempts == 2
    assert len(fake.calls) == 2
    assert "node_retry" in events


def test_errors_that_cannot_help_are_not_retried(make_flow: FlowFactory) -> None:
    fake = FakeProvider([ProviderError("bad key", "Store the key again."), "never"])
    flow = make_flow(_one_llm("retry: {attempts: 3, backoff_s: 0}"), provider=fake)
    result = flow.run(q="x")
    assert result.status == "failed"
    assert len(fake.calls) == 1
    assert "bad key" in (result.error or "")
    assert result.nodes["ask"].status == "failed"


def test_retries_give_up_after_the_last_attempt(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: ProviderError("server busy", retryable=True))
    flow = make_flow(_one_llm("retry: {attempts: 3, backoff_s: 0}"), provider=fake)
    assert flow.run(q="x").status == "failed"
    assert len(fake.calls) == 3


def test_node_timeout(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: "late", delay_s=2)
    flow = make_flow(_one_llm("timeout_s: 0.05\nretry: {attempts: 2, backoff_s: 0}"), provider=fake)
    start = time.perf_counter()
    result = flow.run(q="x")
    assert result.status == "failed"
    assert "took longer than 0.05 s" in (result.error or "")
    assert len(fake.calls) == 2  # a timeout is worth retrying
    assert time.perf_counter() - start < 1.5


def test_fallback_model_is_used_when_the_first_fails(make_flow: FlowFactory) -> None:
    def answer(request: ChatRequest) -> str | ProviderError:
        if request.model == "gpt-4.1-mini":
            return ProviderError("provider down", retryable=True)
        return f"answered by {request.model}"

    fake = FakeProvider(answer)
    flow = make_flow(_one_llm("fallback_model: local"), provider=fake)
    result = flow.run(q="x")
    assert result.outputs == {"answer": "answered by llama3.2"}
    assert result.nodes["ask"].meta == {"fallback_model": "local"}
    assert [c.model for c in fake.calls] == ["gpt-4.1-mini", "llama3.2"]


def test_schema_repair_retries_once_with_the_problems(make_flow: FlowFactory) -> None:
    fake = FakeProvider(["Sure! It is billing.", {"category": "billing", "urgent": False}])
    flow = make_flow(
        """
        nodes:
          classify:
            type: llm
            model: fast
            prompt: Classify.
            output_schema:
              category: {enum: [billing, bug]}
              urgent: {type: boolean}
        """,
        provider=fake,
    )
    result = flow.run()
    assert result.nodes["classify"].output == {"category": "billing", "urgent": False}
    assert result.nodes["classify"].meta == {"repaired": True}
    repair = fake.calls[1].messages[-1].content
    assert "did not match the required format" in repair
    assert "not valid JSON" in repair


def test_schema_failure_after_repair_is_clear(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"category": "refund"}, {"category": "refund", "urgent": "yes"}])
    flow = make_flow(
        """
        nodes:
          classify:
            type: llm
            model: fast
            prompt: Classify.
            output_schema:
              category: {enum: [billing, bug]}
              urgent: {type: boolean}
        """,
        provider=fake,
    )
    result = flow.run()
    assert result.status == "failed"
    error = result.error or ""
    assert "did not match its output_schema after one repair attempt" in error
    assert 'category should be one of "billing", "bug"' in error
    assert len(fake.calls) == 2


def test_fenced_json_replies_are_accepted(make_flow: FlowFactory) -> None:
    fake = FakeProvider(['```json\n{"n": 2}\n```'])
    flow = make_flow(
        """
        nodes:
          count: {type: llm, model: fast, prompt: Count., output_schema: {n: {type: integer}}}
        """,
        provider=fake,
    )
    assert flow.run().nodes["count"].output == {"n": 2}


def test_budget_is_checked_before_each_call(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: "ok", cost_per_call=0.03)
    flow = make_flow(
        """
        nodes:
          a: {type: llm, model: fast, prompt: A}
          b: {type: llm, model: fast, prompt: B, retry: {attempts: 3, backoff_s: 0}}
        edges:
          - [a, b]
        limits: {max_cost_usd: 0.02}
        """,
        provider=fake,
    )
    result = flow.run()
    assert result.status == "failed"
    assert "cost limit for this run of 't' ($0.0200) is reached" in (result.error or "")
    assert len(fake.calls) == 1  # the second call never happened, and was not retried
    assert result.cost_usd == pytest.approx(0.03)


def test_project_run_limit_applies_too(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: "ok", cost_per_call=0.6)  # texo.toml: max 1.0 per run
    flow = make_flow(
        """
        nodes:
          a: {type: llm, model: fast, prompt: A}
          b: {type: llm, model: fast, prompt: B}
          c: {type: llm, model: fast, prompt: C}
        edges: [[a, b], [b, c]]
        """,
        provider=fake,
    )
    assert flow.run().status == "failed"
    assert len(fake.calls) == 2


def test_run_timeout(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          slow: {type: llm, model: fast, prompt: A}
        limits: {timeout_s: 0.1}
        """,
        provider=FakeProvider(lambda r: "late", delay_s=3),
    )
    start = time.perf_counter()
    result = flow.run()
    assert result.status == "failed"
    assert "longer than the flow's timeout (0.1 s)" in (result.error or "")
    assert time.perf_counter() - start < 1.5


def test_a_failure_stops_the_other_branches(make_flow: FlowFactory) -> None:
    def answer(request: ChatRequest) -> str | ProviderError:
        if request.messages[-1].content == "fail":
            return ProviderError("boom")
        return "ok"

    fake = FakeProvider(answer, delay_s=0.0)
    flow = make_flow(
        """
        nodes:
          fan: {type: parallel}
          bad: {type: llm, model: fast, prompt: fail}
          slow: {type: tool, tool: read_url, input: {url: x}}
        edges: [[fan, bad], [fan, slow]]
        """,
        provider=fake,
        tools={"read_url": _sleepy},
    )
    start = time.perf_counter()
    result = flow.run()
    assert result.status == "failed"
    assert "slow" not in {k for k, v in result.nodes.items() if v.status == "completed"}
    # The slow step sleeps for 30 s: far less means it was stopped, however busy the computer is.
    assert time.perf_counter() - start < 10


async def _sleepy(url: str) -> dict[str, str]:
    import asyncio

    await asyncio.sleep(30)
    return {"url": url}


def test_approval_inside_a_loop_is_refused_when_loading(make_flow: FlowFactory) -> None:
    with pytest.raises(CompileError) as exc:
        make_flow(
            """
            nodes:
              repeat:
                type: loop
                max_rounds: 2
                nodes:
                  ok: {type: human_approval}
            """
        )
    assert exc.value.diagnostics[0].code == "approval_nested"


def test_approval_inside_a_map_is_refused_when_loading(make_flow: FlowFactory) -> None:
    with pytest.raises(CompileError) as exc:
        make_flow(
            """
            inputs:
              xs: {type: array}
            nodes:
              each: {type: map, over: $inputs.xs, node: {type: human_approval}}
            """
        )
    assert exc.value.diagnostics[0].code == "approval_nested"
