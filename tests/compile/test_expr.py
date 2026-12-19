"""The safe expression language: what it allows, what it refuses, how it evaluates."""

from __future__ import annotations

from typing import Any

import pytest

from texoflow.compile.expr import MAX_LENGTH, evaluate, evaluate_condition, parse_expr
from texoflow.errors import ExprError

SCOPE: dict[str, Any] = {
    "inputs": {"ticket": "charged twice", "count": 3},
    "classify": {"category": "billing", "urgent": False, "score": 0.8, "tags": ["a", "b"]},
    "item": {"name": "x"},
    "nothing": None,
}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('$classify.category == "billing"', True),
        ("classify.category == 'bug'", False),
        ("$classify.category != 'bug'", True),
        ("not $classify.urgent", True),
        ("$classify.urgent or $inputs.count > 2", True),
        ("$classify.urgent and $inputs.count > 2", False),
        ("$inputs.count >= 3 and $inputs.count <= 3", True),
        ("1 < $inputs.count < 5", True),
        ("5 < $inputs.count < 10", False),
        ("$classify.score > 0.5", True),
        ("$classify.category in ['billing', 'bug']", True),
        ("$classify.category not in ['billing', 'bug']", False),
        ("'twice' in $inputs.ticket", True),
        ("'a' in $classify.tags", True),
        ("$classify.tags.0 == 'a'", True),
        ("$classify.tags[1] == 'b'", True),
        ("$classify.tags.1 == 'b' and $classify.score > 0.5", True),
        ("$classify['category'] == 'billing'", True),
        ("$nothing.field == null", True),
        ('$item.name == "x"', True),
        ("true", True),
        ("False", False),
        ("-1 < 0", True),
        ("'$not a ref' == '$not a ref'", True),
        ("'category' in $classify", True),
    ],
)
def test_allowed_expressions(source: str, expected: bool) -> None:
    assert evaluate_condition(parse_expr(source), SCOPE) is expected


def test_refs_are_collected() -> None:
    expr = parse_expr("$classify.category == 'billing' and $inputs.count > 1 and true")
    assert expr.refs == (("classify", ("category",)), ("inputs", ("count",)))


def test_dollar_inside_strings_is_kept() -> None:
    assert evaluate(parse_expr("'$5'"), {}) == "$5"
    assert evaluate(parse_expr('"a\\"$b"'), {}) == 'a"$b'


def test_boolean_operators_return_values() -> None:
    assert evaluate(parse_expr("$inputs.count and 'yes'"), SCOPE) == "yes"
    assert evaluate(parse_expr("0 or 'fallback'"), SCOPE) == "fallback"
    assert evaluate(parse_expr("0 and 1"), SCOPE) == 0


@pytest.mark.parametrize(
    ("source", "fragment"),
    [
        ('__import__("os").system("x")', "function calls"),
        ("open('/etc/passwd')", "function calls"),
        ("x.__class__", "cannot start with '_'"),
        ("_private == 1", "Names cannot start with '_'"),
        ("1 + 1", "arithmetic"),
        ("a if b else c", "inline if/else"),
        ("[i for i in x]", "comprehensions"),
        ("lambda: 1", "lambdas"),
        ("(x := 1)", "assignments"),
        ("{'a': 1}", "dictionaries"),
        ("f'{x}'", "f-strings"),
        ("x[1:2]", "Indexes must be"),
        ("x[y]", "Indexes must be"),
        ("x[True]", "Indexes must be"),
        ("[x, 1]", "literals only"),
        ("b'bytes' == x", "Only text, numbers"),
        ("1 +", "not valid"),
        ("", "empty"),
        ("   ", "empty"),
        ("$ 1", "Unexpected '$'"),
        ("x == $", "Unexpected '$'"),
        ("x and " * 70 + "x", "too complex"),
    ],
)
def test_refused_expressions(source: str, fragment: str) -> None:
    with pytest.raises(ExprError) as exc:
        parse_expr(source)
    assert fragment in exc.value.message
    assert exc.value.diagnostic.code == "expr"


def test_length_limit() -> None:
    with pytest.raises(ExprError, match="longer than"):
        parse_expr("x == '" + "a" * MAX_LENGTH + "'")


@pytest.mark.parametrize(
    ("source", "fragment"),
    [
        ("$unknown == 1", "Unknown name 'unknown'"),
        ("$classify.missing == 1", "No field 'missing'"),
        ("$classify.tags.5 == 'a'", "out of range"),
        ("$inputs.ticket.length == 1", "Cannot read 'length' from a str"),
        ("$classify.category < 3", "Cannot order str and int"),
        ("$inputs.count in 5", "needs a list or text"),
        ("1 in 'abc'", "needs text on the left"),
        ("-$classify.category", "'-' needs a number"),
        ("$classify.tags.0.x == 1", "Cannot read 'x' from a str"),
        ("$classify in $classify", "Cannot look for a dict in a dict"),
    ],
)
def test_evaluation_errors(source: str, fragment: str) -> None:
    with pytest.raises(ExprError) as exc:
        evaluate(parse_expr(source), SCOPE)
    assert fragment in exc.value.message
    assert exc.value.diagnostic.code == "expr_eval"


def test_condition_must_be_boolean() -> None:
    with pytest.raises(ExprError) as exc:
        evaluate_condition(parse_expr("$inputs.count"), SCOPE)
    assert "not true or false" in exc.value.message
    assert "Compare the value" in exc.value.fix


def test_non_string_source_is_refused() -> None:
    with pytest.raises(ExprError):
        parse_expr(123)  # type: ignore[arg-type]
