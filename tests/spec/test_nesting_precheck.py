"""The fast nesting pre-check never rejects what the YAML parser would accept at that depth."""

from __future__ import annotations

import io

from hypothesis import given, settings
from hypothesis import strategies as st
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import CollectionEndEvent, CollectionStartEvent

from texoflow.spec.yamlio import _surely_too_deep, _yaml

LIMIT = 3
ALPHABET = "[]{}:,- \n'\"#|>a1\t?&*!"


def real_depth(text: str) -> int | None:
    """The deepest collection nesting the parser sees, or None for invalid YAML."""
    depth = deepest = 0
    try:
        for event in _yaml().parse(io.StringIO(text)):
            if isinstance(event, CollectionStartEvent):
                depth += 1
                deepest = max(deepest, depth)
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
    except (YAMLError, ValueError, RecursionError):
        return None
    return deepest


@settings(max_examples=3000, deadline=None)
@given(st.text(alphabet=ALPHABET, max_size=40))
def test_never_rejects_valid_yaml_within_the_limit(text: str) -> None:
    if _surely_too_deep(text, LIMIT) is not None:
        depth = real_depth(text)
        assert depth is None or depth > LIMIT, (text, depth)


@settings(max_examples=500, deadline=None)
@given(st.lists(st.sampled_from(["a: ", "- ", "x: [", "{k: ", "[", "y: v\n", "  "]), max_size=30))
def test_never_rejects_valid_yaml_built_from_real_pieces(pieces: list[str]) -> None:
    text = "".join(pieces)
    if _surely_too_deep(text, LIMIT) is not None:
        depth = real_depth(text)
        assert depth is None or depth > LIMIT, (text, depth)


def test_obvious_cases() -> None:
    assert _surely_too_deep("a: " + "[" * 5, LIMIT) == 1
    assert _surely_too_deep("x: 1\ny: " + "{a: " * 5, LIMIT) == 2
    assert _surely_too_deep("- - - - [[[[", LIMIT) == 1
    assert _surely_too_deep("a: '" + "[" * 9, LIMIT) is None  # inside quotes: unsure
    assert _surely_too_deep("a: x" + "[" * 9, LIMIT) is None  # inside a plain scalar
    assert _surely_too_deep("a: x\n  " + "[" * 9, LIMIT) is None  # maybe a continuation
    assert _surely_too_deep("a: |\n  " + "[" * 9, LIMIT) is None  # block scalar
    assert _surely_too_deep("a: [1, [2]]\n", LIMIT) is None
    assert (
        _surely_too_deep("1\n[{{{", LIMIT) is None
    )  # a top-level scalar continues (found by hypothesis)
    assert _surely_too_deep("x: 1\ny: [[[[", LIMIT) == 2  # a new key on the next line still counts
