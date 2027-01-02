"""What a run says although it goes on, a limit of $0, and defaults of workflow outputs."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.runtime.conftest import FlowFactory
from tests.runtime.test_spending_and_tool_code import Paid, answers
from tests.security.test_daily_budget import set_limits
from texoflow import Agent, workflow
from texoflow.errors import RunError, SpecError
from texoflow.project import Project
from texoflow.providers import ChatResponse, FakeProvider
from texoflow.providers.base import Usage
from texoflow.runtime import context
from texoflow.runtime.checkpoints import MemoryStore
from texoflow.runtime.context import ApprovalRequest, Decision, Event
from texoflow.security import redact

ASK = "nodes: {ask: {type: human_approval, input: hi}}\n"
ONE = "nodes:\n  a: {type: llm, model: fast, prompt: Hello}\n"
LOCAL = """
nodes:
  a: {type: llm, model: "ollama:llama3.2", prompt: One}
  b: {type: llm, model: "ollama:llama3.2", prompt: Two}
edges: [[a, b]]
"""
ON_THIS_COMPUTER = """
[providers.ollama]
kind = "openai_compat"
base_url = "http://localhost:11434/v1"
"""
ZERO = "limits: {max_cost_usd: 0}\n"


def with_ollama(project: Path) -> None:
    toml = project / "texo.toml"
    text = toml.read_text(encoding="utf-8")
    if "[providers.ollama]" not in text:
        toml.write_text(text + ON_THIS_COMPUTER, encoding="utf-8")


# a limit of 0: spend no money ---------------------------------------------------------------


def test_a_model_on_this_computer_may_run_with_a_limit_of_zero(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    with_ollama(project_copy)
    local = answers(0.0)
    result = make_flow(LOCAL + ZERO, providers={"ollama": local}).run()
    assert (result.status, result.cost_usd, local.calls) == ("completed", 0, 2)


def test_a_paid_model_is_refused_before_the_call(make_flow: FlowFactory) -> None:
    paid = answers(0.01)
    result = make_flow(ONE + ZERO, provider=paid).run()
    assert result.status == "failed"
    assert paid.calls == 0
    assert "The cost limit for this run of 't' is $0" in (result.error or "")
    assert "raise limits.max_cost_usd in the flow" in (result.error or "")


@pytest.mark.parametrize("limits", [{"per_run": 0}, {"per_day": 0}])
def test_the_limits_of_the_project_mean_the_same(
    make_flow: FlowFactory, project_copy: Path, limits: dict[str, float]
) -> None:
    set_limits(project_copy, **limits)
    with_ollama(project_copy)
    assert make_flow(LOCAL, providers={"ollama": answers(0.0)}).run().ok
    paid = answers(0.01)
    result = make_flow(ONE, provider=paid).run()
    assert paid.calls == 0
    [setting] = [f"limits.max_cost_usd_{name} in texo.toml" for name in limits]
    assert setting in (result.error or "")


def test_a_model_that_is_not_free_after_all_is_called_once(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    """A server on this computer can pass calls on to a paid one, and say what they cost."""
    with_ollama(project_copy)
    gateway = answers(0.02)
    result = make_flow(LOCAL + ZERO, providers={"ollama": gateway}).run()
    assert result.status == "failed"
    assert gateway.calls == 1
    assert "($0.0000) is reached: $0.0200 spent" in (result.error or "")


def test_an_agent_alone_with_a_limit_of_zero(project_copy: Path) -> None:
    def agent(provider: Any) -> Agent:
        return Agent(
            name="A",
            description="d",
            task="t",
            model="fast",
            limits={"max_cost_usd": 0},
            project=Project.load(project_copy),
            provider=provider,
        )

    assert agent(FakeProvider(["hi"])).run("x").output == {"text": "hi"}
    paid = answers(0.01)
    with pytest.raises(RunError, match=r"agent 'A' is \$0"):
        agent(paid).run("x")
    assert paid.calls == 0


# warnings ------------------------------------------------------------------------------------


def half(reason: str) -> FakeProvider:
    return FakeProvider(lambda _: ChatResponse(text="Half a", stop_reason=reason))


@pytest.mark.parametrize(
    ("reason", "says"),
    [
        ("length", "was cut off at the model's length limit"),
        ("max_tokens", "was cut off at the model's length limit"),
        ("content_filter", "safety filter stopped the answer"),
        ("safety", "safety filter stopped the answer"),
    ],
)
def test_part_of_an_answer_is_used_and_said(
    make_flow: FlowFactory, caplog: pytest.LogCaptureFixture, reason: str, says: str
) -> None:
    events: list[Event] = []
    flow = make_flow(ONE, provider=half(reason), store=MemoryStore(), on_event=events.append)
    with caplog.at_level(logging.WARNING, logger="texoflow"):
        result = flow.run()
    assert result.ok
    [warning] = result.nodes["a"].meta["warnings"]
    assert says in warning
    assert [e.data["message"] for e in events if e.kind == "warning"] == [warning]
    assert "step 'a'" in caplog.text
    assert says in caplog.text


def test_a_whole_answer_has_no_warnings(make_flow: FlowFactory) -> None:
    result = make_flow(ONE, provider=FakeProvider(["All of it"])).run()
    assert "warnings" not in result.nodes["a"].meta


def test_warnings_inside_a_map_are_kept_once_with_the_map(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "inputs: {items: {type: array}}\n"
        "nodes:\n"
        "  all:\n"
        "    type: map\n"
        "    over: $inputs.items\n"
        "    node: {type: llm, model: fast, prompt: Hello}\n",
        provider=half("length"),
        store=MemoryStore(),
    )
    result = flow.run(items=[1, 2, 3])
    assert len(result.nodes["all"].meta["warnings"]) == 1


def test_a_step_that_fails_keeps_its_warnings(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "nodes:\n"
        "  all:\n"
        "    type: loop\n"
        "    max_rounds: 2\n"
        "    until: $b.text == 'x'\n"
        "    nodes:\n"
        "      a: {type: llm, model: fast, prompt: Hello}\n"
        "      b: {type: llm, model: fast, prompt: Hello}\n"
        "    edges: [[a, b]]\n",
        provider=FakeProvider([ChatResponse(text="Half", stop_reason="length")]),
        store=MemoryStore(),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "cut off" in result.nodes["all"].meta["warnings"][0]


def test_an_input_that_does_not_fit_the_agent_is_said(make_flow: FlowFactory) -> None:
    provider = FakeProvider(["ok"])
    flow = make_flow(
        "nodes:\n"
        "  make: {type: transform, set: {questoin: Why?}}\n"
        "  ask:\n"
        "    type: agent\n"
        "    input: $make\n"
        "    agent:\n"
        "      name: A\n"
        "      description: d\n"
        "      task: t\n"
        "      model: fast\n"
        "      input_schema: {question: {type: string}}\n"
        "edges: [[make, ask]]\n",
        provider=provider,
        store=MemoryStore(),
    )
    result = flow.run()
    assert result.ok
    [warning] = result.nodes["ask"].meta["warnings"]
    assert "input_schema of agent 'A'" in warning
    assert "question" in warning


# defaults of outputs -------------------------------------------------------------------------

LEFT_OUT = """
inputs: {urgent: {type: boolean}}
outputs:
  call: {type: string, from: $phone.text, default: nobody was called}
nodes:
  which:
    type: branch
    cases: [{when: $inputs.urgent, goto: phone}]
    default: mail
  phone: {type: transform, template: Ring}
  mail: {type: transform, template: Letter}
edges: [[which, phone], [which, mail]]
"""


def test_an_output_whose_step_was_left_out_has_its_default(make_flow: FlowFactory) -> None:
    flow = make_flow(LEFT_OUT)
    assert flow.run(urgent=True).outputs == {"call": "Ring"}
    assert flow.run(urgent=False).outputs == {"call": "nobody was called"}


def test_the_default_of_an_output_must_fit(make_flow: FlowFactory) -> None:
    with pytest.raises(SpecError, match="Output 'call' default does not match its type string"):
        make_flow(LEFT_OUT.replace("nobody was called", "3"))


# the history ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["sqlite", "memory"])
def test_a_key_in_an_earlier_step_is_masked_when_the_run_ends(
    make_flow: FlowFactory, kind: str
) -> None:
    """The first step gives it as its result before anything has said that it is a secret."""
    key = "correct-horse-battery-9"

    def late(request: Any) -> str:
        if "Second" in str(request.messages):
            redact.remember("late_key", key)
            return "done"
        return f"it is {key}"

    options = {} if kind == "sqlite" else {"store": MemoryStore()}
    flow = make_flow(
        "nodes:\n"
        "  a: {type: llm, model: fast, prompt: First}\n"
        "  b: {type: llm, model: fast, prompt: Second}\n"
        "edges: [[a, b]]\n",
        provider=FakeProvider(late),
        **options,
    )
    result = flow.run()
    saved = flow.runtime.store.nodes(result.run_id)
    assert list(saved) == ["a", "b"]
    assert saved["a"].output == {"text": "it is [secret:late_key]"}
    assert result.nodes["a"].output == saved["a"].output


def test_a_long_step_shows_signs_of_life(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow, "STALE_AFTER_S", 0.04)
    store = MemoryStore()
    seen: list[float] = []

    async def slow(request: Any) -> ChatResponse:
        for _ in range(5):
            await asyncio.sleep(0.05)
            seen.append(store.recent()[0].updated)
        return ChatResponse(text="ok", cost_usd=0.0)

    assert make_flow(ONE, provider=Paid(slow), store=store).run().ok
    assert len(set(seen)) > 1


def test_a_person_who_takes_long_is_no_crash(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ordinary ``approve`` function stops the event loop, but not the signs of life."""
    monkeypatch.setattr(context, "STALE_AFTER_S", 0.04)
    seen: list[float] = []

    def slow(request: ApprovalRequest) -> bool:
        for _ in range(5):
            time.sleep(0.05)
            seen.append(flow.runtime.store.recent()[0].updated)
        return True

    flow = make_flow(ASK)
    assert flow.run(approve=slow).ok
    assert len(set(seen)) > 1
    assert not [t for t in threading.enumerate() if t.name == "texoflow-alive"]


def test_the_signs_of_life_end_with_a_failed_question(make_flow: FlowFactory) -> None:
    def broken(request: ApprovalRequest) -> bool:
        raise ValueError("no")

    result = make_flow(ASK).run(approve=broken)
    assert "The approve callback failed" in (result.error or "")
    assert not [t for t in threading.enumerate() if t.name == "texoflow-alive"]


def test_a_note_in_a_template(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        outputs: {t: {type: string, from: $t.text}}
        nodes:
          ask: {type: human_approval, input: hi}
          t: {type: transform, input: $ask, template: "{{ note or '-' }}"}
        edges: [[ask, t]]
        """
    )
    assert flow.run(approve=lambda _: Decision(approved=True, note="fine")).outputs == {"t": "fine"}
    assert flow.run(approve=lambda _: True).outputs == {"t": "-"}
    waiting = flow.run().run_id
    assert flow.resume(waiting, approved=True).outputs == {"t": "-"}


def test_a_misspelled_name_in_a_template_is_still_an_error(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        outputs: {t: {type: string, from: $t.text}}
        nodes:
          ask: {type: human_approval, input: hi}
          t: {type: transform, input: $ask, template: "{{ noet }}"}
        edges: [[ask, t]]
        """
    )
    assert "noet" in (flow.run(approve=lambda _: True).error or "")


@pytest.mark.parametrize(
    ("model", "sent_and_read", "warned"),
    [
        ("ollama:llama3.2", (6_000, 4_096), True),
        ("ollama:llama3.2", (6_000, 8_000), False),
        ("ollama:llama3.2", (6_000, 0), False),  # the server does not say
        ("ollama:llama3.2", (100, 20), False),  # too short to be cut
        ("fast", (6_000, 4_096), False),  # not on this computer
    ],
)
def test_a_prompt_that_a_local_server_cut_is_pointed_out(
    make_flow: FlowFactory,
    caplog: pytest.LogCaptureFixture,
    model: str,
    sent_and_read: tuple[int, int],
    warned: bool,
) -> None:
    words, read = sent_and_read
    fake = FakeProvider([ChatResponse("ok", usage=Usage(read, 5))])
    text = f'nodes: {{a: {{type: llm, model: "{model}", prompt: "{"word " * words}"}}}}'
    make_flow(text, provider=fake).run().raise_for_status()
    said = [r.message for r in caplog.records if "read only a part" in r.message]
    assert len(said) == int(warned)
    if warned:
        assert "4,096 tokens" in said[0]
        assert "texo doctor" in said[0]
