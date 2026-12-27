"""Answers that end at the model's length limit: never taken for whole ones without a word."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import Agent, RunError
from texoflow.providers import FakeProvider
from texoflow.providers.base import ChatRequest, ChatResponse, ToolCall, Usage

LIMITS = ["length", "max_tokens", "model_context_window_exceeded"]
"""What OpenAI, Anthropic and Gemini call it."""
TEXT = "nodes: {a: {type: llm, model: fast, prompt: Write a report}}"
JSON = """
nodes:
  a:
    type: llm
    model: fast
    prompt: Write a report
    output_schema: {title: {type: string}}
"""
WRITER = """
nodes:
  a:
    type: agent
    agent: {name: Writer, description: Writes, task: Write, model: fast, tools: [web_search]}
"""


def cut(text: str = "", *calls: ToolCall, stop: str = "length") -> ChatResponse:
    return ChatResponse(text, calls, Usage(10, 5), stop_reason=stop)


@pytest.mark.parametrize("stop", LIMITS)
def test_a_text_that_was_cut_off_goes_on_with_a_warning(
    make_flow: FlowFactory, caplog: pytest.LogCaptureFixture, stop: str
) -> None:
    caplog.set_level(logging.WARNING, logger="texoflow")
    fake = FakeProvider([cut("The first half of the rep", stop=stop)])
    result = make_flow(TEXT, provider=fake).run().raise_for_status()
    assert result.nodes["a"].output == {"text": "The first half of the rep"}
    [record] = caplog.records
    assert "step 'a'" in record.message
    assert "cut off" in record.message


def test_a_whole_text_gives_no_warning(
    make_flow: FlowFactory, caplog: pytest.LogCaptureFixture
) -> None:
    make_flow(TEXT, provider=FakeProvider([cut("Done.", stop="stop")])).run().raise_for_status()
    assert caplog.records == []


@pytest.mark.parametrize("text", ["", " \n"])
def test_a_limit_reached_before_the_first_word_is_an_error(
    make_flow: FlowFactory, text: str
) -> None:
    """A model that thinks first can use up its limit on that."""
    result = make_flow(TEXT, provider=FakeProvider([cut(text)])).run()
    assert result.status == "failed"
    assert "length limit before it wrote anything" in (result.error or "")


def test_json_that_was_cut_off_says_so_after_one_shorter_try(make_flow: FlowFactory) -> None:
    fake = FakeProvider([cut('{"title": "A lo'), cut('{"title": "A long')])
    result = make_flow(JSON, provider=fake).run()
    assert result.status == "failed"
    assert "cut off at the model's length limit" in (result.error or "")
    assert "Unterminated" not in (result.error or "")
    assert "keep it shorter" in fake.calls[1].messages[-1].content


def test_a_shorter_second_answer_is_used(make_flow: FlowFactory) -> None:
    fake = FakeProvider([cut('{"title": "A lo'), {"title": "Short"}])
    result = make_flow(JSON, provider=fake).run().raise_for_status()
    assert result.nodes["a"].output == {"title": "Short"}


def test_json_that_is_whole_counts_wherever_the_model_stopped(make_flow: FlowFactory) -> None:
    """Some local models go on with spaces after the last bracket, up to their limit."""
    fake = FakeProvider([cut('{"title": "Whole"}\n\n   ')])
    result = make_flow(JSON, provider=fake).run().raise_for_status()
    assert result.nodes["a"].output == {"title": "Whole"}


@pytest.mark.parametrize("stop", LIMITS)
def test_a_tool_call_that_was_cut_off_is_not_run(make_flow: FlowFactory, stop: str) -> None:
    ran: list[Any] = []

    def web_search(query: str = "", limit: int = 5) -> dict[str, Any]:
        ran.append(query)
        return {"hits": [query]}

    call = ToolCall("c1", "web_search", {"query": "half a que"})
    fake = FakeProvider([cut("", call, stop=stop), "done"], cost_per_call=0.01)
    result = make_flow(WRITER, provider=fake, tools={"web_search": web_search}).run()
    assert result.status == "failed"
    assert ran == []
    assert "'web_search' was cut off" in (result.error or "")
    assert result.cost_usd == pytest.approx(0.01)  # the answer was paid for


def test_an_agents_json_that_was_cut_off_says_so() -> None:
    def answer(request: ChatRequest) -> ChatResponse:
        return cut('{"title": "A lo')

    agent = Agent(
        name="Writer",
        description="Writes",
        task="Write",
        model="fast",
        output_schema={"title": {"type": "string"}},
        provider=FakeProvider(answer),
    )
    with pytest.raises(RunError, match="Agent 'Writer' reply was cut off"):
        agent.run("x")


def test_the_fallback_model_is_asked_when_an_answer_was_cut_off(make_flow: FlowFactory) -> None:
    flow = JSON.replace("model: fast", "model: fast\n    fallback_model: smart")
    fake = FakeProvider([cut('{"title'), cut('{"title'), {"title": "Whole"}])
    result = make_flow(flow, provider=fake).run().raise_for_status()
    assert result.nodes["a"].output == {"title": "Whole"}
