"""Values far larger than any real use are refused quickly, with an error that says what to do."""

from __future__ import annotations

import time

import httpx
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import RunError, SpecError
from texoflow.providers import FakeProvider
from texoflow.runtime.values import MAX_VALUE_BYTES
from texoflow.spec.yamlio import MAX_FILE_BYTES, parse_yaml

COPY = """
inputs:
  value: {type: any}
outputs:
  out: {type: any, from: $copy.value}
nodes:
  copy: {type: transform, set: {value: $inputs.value}}
"""


def test_an_input_over_the_limit_never_starts_a_run(make_flow: FlowFactory) -> None:
    flow = make_flow(COPY)
    with pytest.raises(RunError, match="larger than 10 MB") as caught:
        flow.run(value="x" * (MAX_VALUE_BYTES + 1))
    assert caught.value.fix
    # Bytes count, not characters: this is under the limit by length alone.
    with pytest.raises(RunError, match="larger than 10 MB"):
        flow.run(value="漢" * (MAX_VALUE_BYTES // 3 + 1))


def test_a_large_input_under_the_limit_still_works(make_flow: FlowFactory) -> None:
    value = "x" * 5_000_000
    assert make_flow(COPY).run(value=value).raise_for_status().outputs == {"out": value}


def test_a_value_nested_without_end_is_refused(make_flow: FlowFactory) -> None:
    deep: list[object] = []
    for _ in range(100_000):
        deep = [deep]
    with pytest.raises(RunError) as caught:
        make_flow(COPY).run(value=deep)
    assert caught.value.fix


@pytest.mark.parametrize("levels", [150, 900, 5000])
def test_a_deep_answer_from_outside_is_refused(make_flow: FlowFactory, levels: int) -> None:
    """From a server and from a model, below and above what Python itself can handle."""
    deep = "[" * levels + "]" * levels
    get = make_flow(
        """
        nodes:
          get: {type: http, url: "https://api.example.com/"}
        permissions:
          network: [api.example.com]
        """,
        http_transport=httpx.MockTransport(lambda _: httpx.Response(200, text=deep)),
    )
    ask = make_flow(
        """
        nodes:
          ask:
            type: llm
            model: fast
            prompt: Hello
            output_schema: {a: {type: any}}
        """,
        provider=FakeProvider([f'{{"a": {deep}}}'] * 2),
    )
    for flow in (get, ask):
        error = flow.run().error or ""
        assert "Fix: " in error
        assert "bug in Texo Flow" not in error


def test_a_value_that_holds_itself_is_refused(make_flow: FlowFactory) -> None:
    ring: list[object] = []
    ring.append(ring)
    with pytest.raises(RunError) as caught:
        make_flow(COPY).run(value=ring)
    assert caught.value.fix


@pytest.mark.parametrize("size", [int("9" * 4000), float("nan"), float("inf")])
def test_numbers_json_cannot_hold(make_flow: FlowFactory, size: float) -> None:
    """A huge whole number is JSON and passes through; the others are refused."""
    flow = make_flow(COPY)
    if isinstance(size, int):
        assert flow.run(value=size).raise_for_status().outputs == {"out": size}
        return
    with pytest.raises(RunError) as caught:
        flow.run(value=size)
    assert caught.value.fix


def test_a_model_reply_over_the_limit_fails_the_step(make_flow: FlowFactory) -> None:
    flow = make_flow(
        "nodes:\n  ask: {type: llm, model: fast, prompt: Hello}\n",
        provider=FakeProvider(["x" * (MAX_VALUE_BYTES + 1)]),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "larger than 10 MB" in (result.error or "")
    assert "Fix: " in (result.error or "")


def test_a_response_that_never_ends_is_cut_off(make_flow: FlowFactory) -> None:
    sent = 0

    async def endless():  # type: ignore[no-untyped-def]  # an async byte stream
        nonlocal sent
        while True:
            sent += 65_536
            yield b"x" * 65_536

    flow = make_flow(
        """
        nodes:
          get: {type: http, url: "https://api.example.com/", response: text, max_bytes: 100000}
        permissions:
          network: [api.example.com]
        """,
        http_transport=httpx.MockTransport(lambda _: httpx.Response(200, content=endless())),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "larger than max_bytes (100,000)" in (result.error or "")
    assert sent < 1_000_000


def test_a_flow_file_over_the_limit_is_refused_before_it_is_read() -> None:
    started = time.perf_counter()
    with pytest.raises(SpecError, match="larger than 256 KiB"):
        parse_yaml("version: 1\nname: big\nnodes:\n" + "# x\n" * MAX_FILE_BYTES)
    assert time.perf_counter() - started < 2


def test_more_problems_than_anyone_reads_are_cut_short(make_flow: FlowFactory) -> None:
    nodes = "\n".join(f"  n{i}: {{type: llm, model: none{i}, prompt: x}}" for i in range(500))
    with pytest.raises(SpecError, match="Fix these first") as caught:
        make_flow(f"nodes:\n{nodes}\n")
    assert len(caught.value.diagnostics) < 500
