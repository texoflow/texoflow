"""``load(record=...)`` saves every model answer; ``Replayer`` plays them back."""

from __future__ import annotations

import json
from pathlib import Path

from tests.conftest import FlowFactory
from texoflow.providers import ChatRequest, FakeProvider
from texoflow.providers.base import ChatResponse, Usage
from texoflow.providers.fake import Recorder, Replayer

FLOW = """
nodes:
  a: {type: llm, model: fast, prompt: One.}
  b: {type: llm, model: fast, prompt: Two.}
edges:
  - [a, b]
"""


def test_record_then_replay(make_flow: FlowFactory, tmp_path: Path) -> None:
    recording = tmp_path / "rec.json"
    first = make_flow(FLOW, provider=FakeProvider(["first", "second"]), record=recording).run()
    assert first.raise_for_status().nodes["b"].output == {"text": "second"}
    assert len(json.loads(recording.read_text(encoding="utf-8"))["responses"]) == 2
    again = make_flow(FLOW, provider=Replayer(recording)).run()
    assert again.nodes["a"].output == {"text": "first"}
    assert again.nodes["b"].output == {"text": "second"}


async def test_recorders_sharing_a_file_keep_each_others_answers(tmp_path: Path) -> None:
    recording = tmp_path / "rec.json"
    one = Recorder(FakeProvider(["from one"]), recording)
    two = Recorder(FakeProvider(["from two"]), recording)
    await one.complete(ChatRequest(model="m1", messages=()))
    await two.complete(ChatRequest(model="m2", messages=()))
    replay = Replayer(recording)
    assert (await replay.complete(ChatRequest(model="m1", messages=()))).text == "from one"
    assert (await replay.complete(ChatRequest(model="m2", messages=()))).text == "from two"


class Metered:
    """A provider that says how many tokens it used, as the real ones do."""

    async def complete(self, request: ChatRequest) -> ChatResponse:
        return ChatResponse("ok", usage=Usage(1000, 1000))


def test_a_replay_costs_nothing(make_flow: FlowFactory, tmp_path: Path) -> None:
    recording = tmp_path / "rec.json"
    paid = make_flow(FLOW, provider=Metered(), record=recording).run().raise_for_status()
    assert paid.cost_usd > 0
    limited = FLOW + f"limits: {{max_cost_usd: {paid.cost_usd / 100}}}\n"
    for provider in (Replayer(recording), Recorder(Replayer(recording), tmp_path / "copy.json")):
        flow = make_flow(limited, provider=provider)
        assert flow.run().raise_for_status().cost_usd == 0
        assert flow.history()[0].cost_usd == 0  # nor does it count for the daily limit


def test_providers_given_by_name_are_recorded_too(make_flow: FlowFactory, tmp_path: Path) -> None:
    recording = tmp_path / "rec.json"
    named = {"openai": FakeProvider(["first", "second"])}
    make_flow(FLOW, provider=None, providers=named, record=recording).run().raise_for_status()
    again = make_flow(FLOW, provider=Replayer(recording)).run().raise_for_status()
    assert again.nodes["b"].output == {"text": "second"}
