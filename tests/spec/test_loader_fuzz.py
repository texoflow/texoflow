"""Fuzz: random input to the loader must give a model or a SpecError, never a crash."""

from __future__ import annotations

import contextlib
import json

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from texoflow.errors import SpecError
from texoflow.spec import FlowSpec, parse_yaml, validate
from texoflow.spec.agent import AgentSpec

FUZZ = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])

scalars = (
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20)
)
json_like = st.recursive(
    scalars,
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(st.text(min_size=1, max_size=12), children, max_size=4)
    ),
    max_leaves=25,
)
keys = st.sampled_from(
    [
        "version",
        "name",
        "nodes",
        "edges",
        "inputs",
        "outputs",
        "type",
        "model",
        "prompt",
        "agent",
        "cases",
        "when",
        "goto",
        "limits",
        "$x",
    ]
)
flow_like = st.dictionaries(keys, json_like, max_size=6)


def _load(text: str) -> None:
    try:
        tree = parse_yaml(text)
        validate(FlowSpec, tree)
    except SpecError:
        pass


@FUZZ
@given(st.text(max_size=400))
@example("-_")
def test_random_text_never_crashes(text: str) -> None:
    _load(text)


@FUZZ
@given(st.text(alphabet="-+_.:0129abefoxTZ ", max_size=24))
def test_almost_numbers_and_dates_never_crash(text: str) -> None:
    _load(f"name: {text}\n")


@FUZZ
@given(flow_like)
def test_random_structures_never_crash(data: dict[str, object]) -> None:
    # JSON is valid YAML: this reaches the validator with odd but parseable shapes.
    _load(json.dumps(data))


@FUZZ
@given(st.text(alphabet="!&*[]{}:-|>'\"#%@` \n\tabc012", max_size=200))
def test_yaml_punctuation_never_crashes(text: str) -> None:
    _load(text)


@FUZZ
@given(
    st.dictionaries(
        st.sampled_from(
            ["version", "id", "name", "description", "task", "model", "tools", "limits", "color"]
        ),
        json_like,
        max_size=8,
    )
)
def test_random_agents_never_crash(data: dict[str, object]) -> None:
    with contextlib.suppress(SpecError):
        validate(AgentSpec, parse_yaml(json.dumps(data)))
