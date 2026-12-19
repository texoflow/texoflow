"""Fuzz: expressions never crash, never run code, and evaluate only to plain values."""

from __future__ import annotations

import ast
import builtins
import contextlib
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from texoflow.compile.expr import evaluate, parse_expr
from texoflow.errors import ExprError

FUZZ = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])

names = st.sampled_from(["$a", "$a.b", "$a.c.0", "$inputs.x", "a.b", "true", "null", "x"])
literals = st.sampled_from(["1", "2.5", "'s'", '"t"', "[1, 2]", "['a']", "-3"])
operators = st.sampled_from(["==", "!=", "<", "<=", ">", ">=", "in", "not in"])


@st.composite
def expressions(draw: st.DrawFn, depth: int = 0) -> str:
    if depth > 3 or draw(st.booleans()):
        left = draw(names | literals)
        return f"{left} {draw(operators)} {draw(names | literals)}"
    joiner = draw(st.sampled_from([" and ", " or "]))
    parts = [draw(expressions(depth + 1)) for _ in range(draw(st.integers(1, 3)))]
    text = joiner.join(f"({p})" for p in parts)
    return f"not ({text})" if draw(st.booleans()) else text


SCOPE: dict[str, Any] = {"a": {"b": 1, "c": ["x"]}, "inputs": {"x": "hello"}, "x": [1, 2]}


_REAL_COMPILE = builtins.compile


def _forbidden(*args: object, **kwargs: object) -> None:
    raise AssertionError("an expression tried to run code")


def _ast_only_compile(
    source: Any, filename: Any, mode: Any, flags: int = 0, *a: Any, **k: Any
) -> Any:
    """ast.parse calls compile with PyCF_ONLY_AST, which builds a tree and never code."""
    if not flags & ast.PyCF_ONLY_AST:
        raise AssertionError("an expression tried to compile code")
    return _REAL_COMPILE(source, filename, mode, flags, *a, **k)


def guarded(source: str, *, run: bool = True) -> Any:
    """Parse (and evaluate) with eval, exec and compile disabled for the duration."""
    saved = {name: getattr(builtins, name) for name in ("eval", "exec", "compile")}
    builtins.eval = _forbidden
    builtins.exec = _forbidden
    builtins.compile = _ast_only_compile
    try:
        expr = parse_expr(source)
        return evaluate(expr, SCOPE) if run else expr
    finally:
        for name, original in saved.items():
            setattr(builtins, name, original)


@FUZZ
@given(st.text(max_size=120))
def test_random_text_never_crashes(source: str) -> None:
    with contextlib.suppress(ExprError):
        guarded(source)


@FUZZ
@given(expressions())
def test_generated_expressions_parse_and_evaluate_safely(source: str) -> None:
    try:
        value = guarded(source)
    except ExprError:
        return
    assert value is None or isinstance(value, bool | int | float | str | list | dict)


@FUZZ
@given(st.text(alphabet="$._()[]{}'\"=<>!+-*/%&|^~:,@ abcxyz0123", max_size=80))
def test_python_punctuation_never_crashes(source: str) -> None:
    with contextlib.suppress(ExprError):
        guarded(source, run=False)
