"""The workflow's time limit measures the work, not how long a person takes to answer."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow.providers import ChatRequest, FakeProvider
from texoflow.runtime.context import ApprovalRequest

READING = 2.3
"""Longer than the whole limit, which still leaves room for a computer that stands still a while."""
ASK = """
nodes:
  ask: {type: human_approval, input: Hello}
  send: {type: transform, set: {text: $ask.value}}
edges: [[ask, send]]
limits: {timeout_s: 2}
"""


def reads(request: ApprovalRequest) -> bool:
    """A person at a terminal: nothing else runs until the answer is there."""
    time.sleep(READING)
    return True


async def reads_elsewhere(request: ApprovalRequest) -> bool:
    """A person at a web page: the other steps go on."""
    await asyncio.sleep(READING)
    return True


class Slow:
    """A model that takes as many seconds as the prompt says."""

    async def complete(self, request: ChatRequest) -> Any:
        await asyncio.sleep(float(request.messages[-1].content))
        return await FakeProvider(["ok"]).complete(request)


@pytest.mark.parametrize("person", [reads, reads_elsewhere])
def test_reading_does_not_use_up_the_time_limit(make_flow: FlowFactory, person: Any) -> None:
    result = make_flow(ASK).run(approve=person).raise_for_status()
    assert result.nodes["send"].output == {"text": "Hello"}


@pytest.mark.parametrize("person", [reads, reads_elsewhere])
def test_nor_does_it_in_a_resumed_run(make_flow: FlowFactory, person: Any) -> None:
    flow = make_flow(
        """
        nodes:
          first: {type: human_approval, input: One}
          second: {type: human_approval, input: Two}
        edges: [[first, second]]
        limits: {timeout_s: 2}
        """
    )
    paused = flow.run()
    assert paused.status == "paused"
    done = flow.resume(paused.run_id, approved=True, approve=person).raise_for_status()
    assert done.nodes["second"].output["approved"] is True


def test_two_people_may_read_at_the_same_time(make_flow: FlowFactory) -> None:
    async def person(request: ApprovalRequest) -> bool:
        await asyncio.sleep(READING if request.node == "one" else READING / 2)
        return True

    flow = make_flow(
        """
        nodes:
          one: {type: human_approval, input: One}
          two: {type: human_approval, input: Two}
          both: {type: merge}
        edges: [[one, both], [two, both]]
        limits: {timeout_s: 2}
        """
    )
    assert flow.run(approve=person).status == "completed"


@pytest.mark.parametrize("person", [reads, reads_elsewhere])
def test_the_limit_still_ends_slow_steps_after_an_approval(
    make_flow: FlowFactory, person: Any
) -> None:
    """Work before and after the answer counts together: 2 s and then 2 s are more than 3 s."""
    flow = make_flow(
        """
        nodes:
          before: {type: llm, model: fast, prompt: "2"}
          ask: {type: human_approval, input: $before.text}
          after: {type: llm, model: fast, prompt: "2"}
          never: {type: llm, model: fast, prompt: "0"}
        edges: [[before, ask], [ask, after], [after, never]]
        limits: {timeout_s: 3}
        """,
        provider=Slow(),
    )
    result = flow.run(approve=person)
    assert result.status == "failed"
    assert "longer than the flow's timeout (3 s)" in (result.error or "")
    assert result.nodes["ask"].status == "completed"  # the answer is kept for resume()
    assert "never" not in result.nodes


@pytest.mark.parametrize(
    "beside",
    [
        '{type: llm, model: fast, prompt: "30"}',
        "{type: map, over: $inputs.xs, node: {type: llm, model: fast, prompt: '30'}}",
        "{type: loop, max_rounds: 2, nodes: {ask: {type: llm, model: fast, prompt: '30'}}}",
    ],
)
def test_a_question_does_not_give_the_steps_beside_it_more_time(
    make_flow: FlowFactory, beside: str
) -> None:
    async def nobody(request: ApprovalRequest) -> bool:
        await asyncio.sleep(30)
        return True

    flow = make_flow(
        f"""
        inputs: {{xs: {{type: array, default: [1, 2]}}}}
        nodes:
          ask: {{type: human_approval, input: Hello}}
          beside: {beside}
          both: {{type: merge}}
        edges: [[ask, both], [beside, both]]
        limits: {{timeout_s: 0.8}}
        """,
        provider=Slow(),
    )
    start = time.perf_counter()
    result = flow.run(approve=nobody)
    assert result.status == "failed"
    assert "longer than the flow's timeout" in (result.error or "")
    assert time.perf_counter() - start < 10


def test_a_steps_own_limit_counts_while_a_person_reads(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          ask: {type: human_approval, input: Hello}
          beside: {type: llm, model: fast, prompt: "30", timeout_s: 0.2}
          both: {type: merge}
        edges: [[ask, both], [beside, both]]
        # Far from the step's limit: on a computer that stands still, both could run out at once.
        limits: {timeout_s: 10}
        """,
        provider=Slow(),
    )
    result = flow.run(approve=reads_elsewhere)
    assert "Node 'beside' took longer than 0.2 s" in (result.error or "")


def test_an_approval_may_have_a_limit_of_its_own(make_flow: FlowFactory) -> None:
    flow = make_flow(ASK.replace("input: Hello}", "input: Hello, timeout_s: 0.2}"))
    result = flow.run(approve=reads_elsewhere)
    assert "Node 'ask' took longer than 0.2 s" in (result.error or "")


def test_a_broken_callback_is_named_and_not_the_limit(make_flow: FlowFactory) -> None:
    def person(request: ApprovalRequest) -> bool:
        time.sleep(READING)
        raise OSError("the terminal is gone")

    assert "The approve callback failed" in (make_flow(ASK).run(approve=person).error or "")
