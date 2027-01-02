"""Answers that end at the model's length limit, or that a filter held back.

File and run have to agree on what is still of use, and on what must never be run.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from tests.export.conftest import Both, Town
from tests.export.protocols import PROTOCOLS, Answer, Asked, answer
from texoflow import load

Fails = Callable[..., tuple[str, str]]

TEXT = """
    inputs: {text: {type: string}}
    outputs: {a: {type: string, from: $first.text}}
    nodes:
      first: {type: llm, model: fast, prompt: Go., input: $inputs.text, retry: {attempts: 2}}
"""
JSON = """
    inputs: {text: {type: string}}
    outputs: {a: {type: any, from: $first}}
    nodes:
      first:
        type: llm
        model: fast
        prompt: Go.
        input: $inputs.text
        output_schema: {title: {type: string}}
"""
AGENT = """
    inputs: {text: {type: string}}
    outputs: {a: {type: any, from: $first}}
    nodes: {first: {type: agent, agent: worker, input: $inputs.text, retry: {attempts: 2}}}
"""


def worker(town: Town, *lines: str) -> None:
    about = ["name: Worker", "description: Works.", "task: Work.", "model: fast", "tools: [shout]"]
    town.agent("worker", "\n".join([*about, *lines]))


def test_a_text_goes_on_with_a_warning(
    both: Both,
    town: Town,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    town.server.rules.append(lambda _: answer("Half a sen", ended="cut off"))
    worker(town)
    for flow in (TEXT, AGENT):
        caplog.clear()
        done = both(town.flow(flow), text="x")
        assert "Half a sen" in json.dumps(done.outputs)
        assert sum("cut off at" in record.getMessage() for record in caplog.records) == 1
        assert "Warning: The answer of small was cut off at its" in capsys.readouterr().err


def test_a_text_that_a_filter_ended_goes_on_with_a_warning(
    both: Both,
    both_fail: Fails,
    town: Town,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    town.server.rules.append(lambda _: answer("Half a sen", ended="blocked"))
    worker(town)
    for flow in (TEXT, AGENT):
        if (
            town.server.protocol is PROTOCOLS["anthropic"]
        ):  # it declines as a whole, whatever it wrote before
            both_fail(town.flow(flow), text="x")
            continue
        caplog.clear()
        done = both(town.flow(flow), text="x")
        assert "Half a sen" in json.dumps(done.outputs)
        assert sum("safety filter" in record.getMessage() for record in caplog.records) == 1
        assert capsys.readouterr().err.count("The answer of small was ended by a") == 1


@pytest.mark.parametrize("kind", ["llm", "agent"])
def test_half_an_answer_in_json(kind: str, both: Both, both_fail: Fails, town: Town) -> None:
    worker(town, "output_schema: {title: {type: string}}")
    path = town.flow(JSON if kind == "llm" else AGENT)
    half = answer('{"title": "Ho', ended="cut off")
    town.server.rules[:] = [lambda _: half]
    for message in both_fail(path, text="x"):
        assert "cut off" in message

    def shorter(asked: Asked) -> Answer:
        return answer({"title": "Ho"}) if "keep it shorter" in asked.turns[-1][1] else half

    town.server.rules[:] = [shorter]
    assert both(path, text="x").outputs["a"] == {"title": "Ho"}
    # The limit was reached, but nothing is missing.
    town.server.rules[:] = [lambda _: answer({"title": "Hey"}, ended="cut off")]
    done = both(path, text="x")
    assert done.outputs["a"] == {"title": "Hey"}
    assert len(done.requests) == 1


def _note_calls(town: Town) -> None:
    """The tool leaves a file behind, so that a test can see whether it ran."""
    (town.root / "town_tools.py").write_text(
        "from pathlib import Path\n\n"
        "def shout(text, times=1):\n"
        "    Path(__file__).with_name('called.txt').write_text('yes')\n"
        "    return {'text': text}\n",
        encoding="utf-8",
    )


def test_half_a_call_is_not_run(both_fail: Fails, town: Town) -> None:
    _note_calls(town)
    worker(town)
    town.server.rules[:] = [lambda _: answer(calls=[("shout", {"text": "x"})], ended="cut off")]
    for message in both_fail(town.flow(AGENT), text="x"):
        assert "call of 'shout' was cut off at its length limit, so it was not run" in message
    assert not (town.root / "called.txt").exists()


def test_a_call_that_does_not_fit_its_schema_is_not_run(both_fail: Fails, town: Town) -> None:
    if town.server.protocol is not PROTOCOLS["anthropic"]:
        pytest.skip("only Anthropic ends an answer this way")
    _note_calls(town)
    worker(town)
    town.server.rules[:] = [lambda _: answer(calls=[("shout", {"text": "x"})], ended="misfit")]
    for message in both_fail(town.flow(AGENT), text="x"):
        assert "did not fit its schema, so it was not run" in message
    assert not (town.root / "called.txt").exists()


@pytest.mark.parametrize("flow", [TEXT, JSON, AGENT])
def test_nothing_before_the_limit(flow: str, both_fail: Fails, town: Town) -> None:
    worker(town)
    town.server.rules[:] = [lambda _: answer("", ended="cut off")]
    for message in both_fail(town.flow(flow), text="x"):
        assert "reached its length limit before it wrote anything" in message


@pytest.mark.parametrize("flow", [TEXT, JSON, AGENT])
def test_an_answer_that_is_held_back(flow: str, both_fail: Fails, town: Town) -> None:
    worker(town)
    town.server.rules[:] = [lambda _: answer(ended="blocked")]
    both_fail(town.flow(flow), text="x")


def test_a_step_with_an_empty_answer_is_done(both: Both, town: Town) -> None:
    """Without a reason, nothing is known to be wrong."""
    town.server.rules[:] = [lambda _: answer("")]
    assert both(town.flow(TEXT), text="x").outputs == {"a": ""}
    assert load(town.root / "workflows" / "town.flow.yaml", checkpoints=False).name == "town"
