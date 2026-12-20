"""``load(record=...)`` saves every model answer; ``Replayer`` plays them back."""

from __future__ import annotations

import json
from pathlib import Path

from tests.conftest import FlowFactory
from texoflow.providers import ChatRequest, FakeProvider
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
