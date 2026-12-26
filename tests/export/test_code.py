"""Text from a workflow file stays text in the Python that is written, whatever it holds."""

from __future__ import annotations

import ast
import io
import tokenize

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from texoflow.export.code import (
    block_text,
    call,
    comment,
    docstring,
    flat,
    lay_out,
    literal,
    one_line,
    quoted,
    wrapped,
)

NASTY = st.text(
    st.sampled_from(["\"", "'", "\\", "\n", "\r", "\t", " ", "a", "{", "}", "#", "\0", "\x0c",
                     "\x85", "\u2028", "\u202e", "\u200b", "\U000e0041", "é", "x", "N"]),
    max_size=24,
)  # fmt: skip
MANY = settings(max_examples=1500, deadline=None)


@MANY
@given(NASTY)
@example('"""')
@example('x\\"""')
@example('""""')
@example("\\")
def test_literals_mean_the_text(text: str) -> None:
    for written in (quoted(text), block_text(text)):
        assert ast.literal_eval(written) == text
        assert all(c in "\n\t" or c.isprintable() for c in written)


@MANY
@given(st.lists(NASTY, min_size=1, max_size=3), st.sampled_from(["", "    "]))
@example(['"""'], "")
@example(['""""\nimport os'], "")
@example(['\\"""', '"'], "")
@example(["\\"], "    ")
def test_a_docstring_is_one_text(texts: list[str], indent: str) -> None:
    lines = [line for text in texts for line in wrapped(one_line(text), 40)]
    body = "\n".join(docstring(lines, indent))
    head = "def f():\n" if indent else ""
    [statement] = ast.parse(head + body).body
    if isinstance(statement, ast.FunctionDef):
        [statement] = statement.body  # type: ignore[assignment] - the only one, as just checked
    assert isinstance(statement, ast.Expr)
    assert isinstance(statement.value, ast.Constant)
    assert statement.value.value.split() == " ".join(lines).split()


@MANY
@given(NASTY)
def test_a_comment_is_only_a_comment(text: str) -> None:
    written = "\n".join(comment(text, "    ")) + "\n"
    kinds = {token.type for token in tokenize.generate_tokens(io.StringIO(written).readline)}
    assert kinds <= {tokenize.COMMENT, tokenize.NL, tokenize.ENDMARKER, tokenize.NEWLINE}


JSON = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | NASTY,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(NASTY, inner, max_size=3),
    max_leaves=10,
)


@settings(max_examples=500, deadline=None)
@given(JSON, st.sampled_from([0, 4, 40]))
def test_values_mean_the_same_laid_out_or_not(value: object, indent: int) -> None:
    assert ast.literal_eval(flat(literal(value))) == value
    laid_out = lay_out(literal(value), indent=" " * indent)
    assert ast.literal_eval(f"(\n{laid_out}\n)") == value


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_a_number_without_a_literal(value: float) -> None:
    with pytest.raises(ValueError, match="not plain data"):
        literal(value)


def test_a_call_leaves_out_what_is_not_given() -> None:
    assert flat(call("f", literal(1), a=literal("x"), b=None)) == 'f(1, a="x")'
