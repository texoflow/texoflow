"""Safe expressions for ``branch``, ``loop.until`` and router rules.

The language: comparisons (``== != < <= > >= in not in``), ``and`` / ``or`` / ``not``,
field access (``$classify.category``, ``$review.sources.0``), and literals (strings, numbers,
``true`` / ``false`` / ``null``, lists of literals). The ``$`` prefix is optional.

Parsing uses Python's ``ast`` with an allowlist; evaluation walks the tree itself.
Nothing is ever passed to ``eval``: no calls, no imports, no private attributes.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from keyword import iskeyword
from typing import Any

from texoflow.errors import ExprError

MAX_LENGTH = 500
MAX_NODES = 120
_LITERAL_NAMES: dict[str, Any] = {
    "true": True, "false": False, "null": None, "True": True, "False": False, "None": None,
}  # fmt: skip
_ALLOWED = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Name, ast.Load, ast.Attribute, ast.Subscript, ast.Constant, ast.List, ast.Tuple,
)  # fmt: skip
_PLAIN_NAMES = {
    "Call": "function calls",
    "BinOp": "arithmetic",
    "IfExp": "inline if/else",
    "Lambda": "lambdas",
    "ListComp": "comprehensions",
    "SetComp": "comprehensions",
    "DictComp": "comprehensions",
    "GeneratorExp": "comprehensions",
    "NamedExpr": "assignments",
    "Dict": "dictionaries",
    "Set": "sets",
    "JoinedStr": "f-strings",
    "Starred": "unpacking",
    "Await": "await",
    "Yield": "yield",
    "YieldFrom": "yield",
    "Slice": "slices",
}
_FIX = (
    "Use comparisons, and/or/not, field access and literals, "
    'e.g. $classify.category == "billing" and not $classify.urgent.'
)


@dataclass(frozen=True)
class Expr:
    """A parsed, checked expression."""

    source: str
    tree: ast.Expression
    refs: tuple[tuple[str, tuple[str, ...]], ...]
    """Every value used: (root name, field path), e.g. ("classify", ("category",))."""


def _word(source: str, start: int) -> str:
    end = start
    while end < len(source) and (source[end].isalnum() or source[end] == "_"):
        end += 1
    return source[start:end]


def _normalise(source: str) -> str:  # noqa: PLR0912 - one branch per kind of character
    """Make reference syntax valid Python, leaving string literals untouched.

    - drops the optional ``$`` before names: ``$classify.urgent`` → ``classify.urgent``
    - turns numeric fields into indexes: ``$review.sources.0`` → ``review.sources[0]``
    - does the same with fields that are Python words: ``$bug.class`` → ``bug["class"]``
    """
    out: list[str] = []
    quote: str | None = None
    in_name = False
    i = 0
    while i < len(source):
        char = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""
        if quote is not None:
            out.append(char)
            if char == "\\" and nxt:
                out.append(nxt)
                i += 1
            elif char == quote:
                quote = None
        elif char in "'\"":
            quote = char
            in_name = False
            out.append(char)
        elif char == "$":
            if not (nxt.isascii() and nxt.isalpha()):
                raise ExprError(f"Unexpected '$' in expression: {source!r}.", _FIX, code="expr")
        elif char == "." and nxt.isdigit() and (in_name or (out and out[-1] == "]")):
            j = i + 1
            while j < len(source) and source[j].isdigit():
                j += 1
            out.append(f"[{source[i + 1 : j]}]")
            i = j
            continue
        elif char == "." and in_name and (word := _word(source, i + 1)) and iskeyword(word):
            out.append(f'["{word}"]')
            i += 1 + len(word)
            continue
        else:
            if char.isalpha() or char == "_":
                in_name = True
            elif not char.isdigit():
                in_name = False
            out.append(char)
        i += 1
    return "".join(out)


def _chain(node: ast.expr) -> tuple[str, tuple[str, ...]] | None:
    """``a.b.0`` → ("a", ("b", "0")); None if the chain does not start at a name."""
    parts: list[str] = []
    while True:
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Subscript):
            key = node.slice
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str | int)):
                return None
            if isinstance(key.value, bool):
                return None
            parts.append(str(key.value))
            node = node.value
        elif isinstance(node, ast.Name):
            return node.id, tuple(reversed(parts))
        else:
            return None


def _check(tree: ast.Expression, source: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Allow only the few kinds of syntax that a condition needs. Returns the references in it."""
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise ExprError(
            f"Expression is too complex ({len(nodes)} parts).",
            "Split it across several branch cases.",
            code="expr",
        )
    refs: list[tuple[str, tuple[str, ...]]] = []
    for node in nodes:
        if not isinstance(node, _ALLOWED):
            what = _PLAIN_NAMES.get(type(node).__name__, type(node).__name__)
            raise ExprError(f"Expressions cannot use {what}: {source!r}.", _FIX, code="expr")
        if isinstance(node, ast.Constant) and not (
            node.value is None or isinstance(node.value, str | int | float | bool)
        ):
            raise ExprError(
                f"Only text, numbers, true, false and null are allowed: {source!r}.",
                _FIX,
                code="expr",
            )
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ExprError(f"Field names cannot start with '_': {source!r}.", _FIX, code="expr")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise ExprError(f"Names cannot start with '_': {source!r}.", _FIX, code="expr")
        if isinstance(node, ast.Subscript) and _chain(node) is None:
            raise ExprError(
                f"Indexes must be a literal number or text: {source!r}.", _FIX, code="expr"
            )
        if isinstance(node, ast.List | ast.Tuple) and not all(
            isinstance(e, ast.Constant)
            or (isinstance(e, ast.UnaryOp) and isinstance(e.operand, ast.Constant))
            for e in node.elts
        ):
            raise ExprError(f"Lists may contain literals only: {source!r}.", _FIX, code="expr")
    seen: set[int] = set()
    for node in nodes:
        if id(node) in seen or not isinstance(node, ast.Attribute | ast.Subscript | ast.Name):
            continue
        chain = _chain(node)
        if chain is None or chain[0] in _LITERAL_NAMES:
            continue
        refs.append(chain)
        seen.update(id(n) for n in ast.walk(node))
    return tuple(refs)


def parse_expr(source: str) -> Expr:
    """Parse and check an expression. Raises ExprError with a plain message."""
    if not isinstance(source, str) or not source.strip():
        raise ExprError("Expression is empty.", _FIX, code="expr")
    if len(source) > MAX_LENGTH:
        raise ExprError(
            f"Expression is longer than {MAX_LENGTH} characters.",
            "Split it across several branch cases.",
            code="expr",
        )
    text = _normalise(source)
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ExprError(f"Expression is not valid: {source!r}.", _FIX, code="expr") from None
    return Expr(source=source, tree=tree, refs=_check(tree, source))


# ----------------------------------------------------------------- evaluate


def _get(base: Any, key: str, expr: Expr) -> Any:
    """One step into a value. What is null stays null all the way down."""
    if base is None:
        return None
    if isinstance(base, Mapping):
        if key not in base and key not in getattr(base, "may_lack", ()):
            raise ExprError(
                f"No field '{key}' while evaluating {expr.source!r}.",
                "Check the field name against the node's output.",
                code="expr_eval",
            )
        return base[key]
    if isinstance(base, list) and key.lstrip("-").isdigit():
        index = int(key)
        if -len(base) <= index < len(base):
            return base[index]
        raise ExprError(
            f"Index {index} is out of range in {expr.source!r}.",
            "Check that the list has enough items before this step reads one.",
            code="expr_eval",
        )
    raise ExprError(
        f"Cannot read '{key}' from a {type(base).__name__} in {expr.source!r}.",
        "Read a field of an object, or an item of a list; check what the step before returns.",
        code="expr_eval",
    )


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _compare(  # noqa: PLR0911 - one return per comparison operator
    op: ast.cmpop, left: Any, right: Any, expr: Expr
) -> bool:
    """One comparison. Values that cannot be ordered are an error, not False."""
    if isinstance(op, ast.Eq):
        return bool(left == right)
    if isinstance(op, ast.NotEq):
        return bool(left != right)
    if isinstance(op, ast.In | ast.NotIn):
        if not isinstance(right, (list, str, Mapping)):
            raise ExprError(
                f"'in' needs a list or text on the right in {expr.source!r}.",
                'Write it like $classify.category in ["billing", "refund"].',
                code="expr_eval",
            )
        if isinstance(right, str) and not isinstance(left, str):
            raise ExprError(
                f"'in' text needs text on the left in {expr.source!r}.",
                'Write it like "refund" in $draft.text.',
                code="expr_eval",
            )
        try:
            found = left in right
        except TypeError:  # e.g. looking for a mapping among mapping keys
            raise ExprError(
                f"Cannot look for a {type(left).__name__} in a {type(right).__name__} in "
                f"{expr.source!r}.",
                "Look for text or a number.",
                code="expr_eval",
            ) from None
        return found if isinstance(op, ast.In) else not found
    if not (
        (_number(left) and _number(right)) or (isinstance(left, str) and isinstance(right, str))
    ):
        raise ExprError(
            f"Cannot order {type(left).__name__} and {type(right).__name__} in {expr.source!r}.",
            "Compare numbers with numbers and text with text.",
            code="expr_eval",
        )
    if isinstance(op, ast.Lt):
        return bool(left < right)
    if isinstance(op, ast.LtE):
        return bool(left <= right)
    if isinstance(op, ast.Gt):
        return bool(left > right)
    return bool(left >= right)


def _eval(  # noqa: PLR0911, PLR0912 - one branch per allowed syntax element
    node: ast.AST, scope: Mapping[str, Any], expr: Expr
) -> Any:
    """Work out one part of a condition that ``_check`` has allowed."""
    if isinstance(node, ast.Expression):
        return _eval(node.body, scope, expr)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in _LITERAL_NAMES:
            return _LITERAL_NAMES[node.id]
        if node.id not in scope:
            raise ExprError(
                f"Unknown name '{node.id}' in {expr.source!r}.",
                "Use $inputs.<name> or $<node>.<field>.",
                code="expr_eval",
            )
        return scope[node.id]
    if isinstance(node, ast.Attribute):
        return _get(_eval(node.value, scope, expr), node.attr, expr)
    if isinstance(node, ast.Subscript):
        key = node.slice
        if not isinstance(key, ast.Constant):  # pragma: no cover - rejected by _check
            raise ExprError(f"Unsupported index in {expr.source!r}.", _FIX, code="expr")
        return _get(_eval(node.value, scope, expr), str(key.value), expr)
    if isinstance(node, ast.List | ast.Tuple):
        return [_eval(e, scope, expr) for e in node.elts]
    if isinstance(node, ast.UnaryOp):
        value = _eval(node.operand, scope, expr)
        if isinstance(node.op, ast.Not):
            return not value
        if not _number(value):
            raise ExprError(
                f"'-' needs a number in {expr.source!r}.",
                "Use it with a field of type number or integer.",
                code="expr_eval",
            )
        return -value
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for value_node in node.values:
                result = _eval(value_node, scope, expr)
                if not result:
                    return result
            return result
        result = False
        for value_node in node.values:
            result = _eval(value_node, scope, expr)
            if result:
                return result
        return result
    if isinstance(node, ast.Compare):
        left = _eval(node.left, scope, expr)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval(comparator, scope, expr)
            if not _compare(op, left, right, expr):
                return False
            left = right
        return True
    raise ExprError(
        f"Unsupported expression {expr.source!r}.", _FIX, code="expr"
    )  # pragma: no cover


def evaluate(expr: Expr, scope: Mapping[str, Any]) -> Any:
    """Evaluate a parsed expression against ``scope`` (``inputs``, node outputs, ``item``...)."""
    return _eval(expr.tree, scope, expr)


def evaluate_condition(expr: Expr, scope: Mapping[str, Any]) -> bool:
    """Evaluate an expression that must give true or false."""
    value = evaluate(expr, scope)
    if not isinstance(value, bool):
        raise ExprError(
            f"Condition {expr.source!r} gave {type(value).__name__}, not true or false.",
            "Compare the value, e.g. $node.count > 0.",
            code="expr_eval",
        )
    return value
