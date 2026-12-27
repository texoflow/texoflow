"""Templates in prompts and transform nodes: Jinja2's sandbox, with a limit on what they build.

The sandbox keeps templates away from Python internals, files and imports, but not from the
computer's memory: ``'x' * 10**9`` is over long before its output could be measured. So one meter
per template counts what is about to be built, over all its steps, and the few features that make
much out of little and that no prompt needs are switched off.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from functools import cache, lru_cache
from types import CodeType
from typing import Any

from texoflow.errors import RunError

MAX_RENDERED_CHARS = 1_000_000
MAX_TEMPLATE_RANGE = 10_000
MAX_TEMPLATE_WORK = 100_000_000
"""Characters one template may build on the way to its output, added up over all its steps. Far
more than any prompt needs, even one put together line by line; it only stops runaway ones."""
LOOP_STEP = 200
CALL_STEP = 1_000
"""What one turn of a loop and one call count for, so that nested loops and macros that call
themselves come to an end within a second or two."""
MAX_POWER = 64
MAX_NUMBER_BITS = 10_000
MAX_INDENT = 100
_LONGEST_FLOAT = 320
"""Digits ``%f`` writes for the largest number."""

_USE_FORMAT = (
    """use the format filter, like {{ "%5.2f" | format(price) }} or {{ "%-10s" | format(name) }}"""
)
_NO_METHODS = {
    **dict.fromkeys(("format", "format_map", "center", "ljust", "rjust", "zfill"), _USE_FORMAT),
    "expandtabs": "use replace('\\t', '    ')",
    "translate": "use replace()",
    "encode": "templates only make text",
    "to_bytes": "templates only make text",
}
_NO_FILTERS = {
    "center": _USE_FORMAT,
    "urlize": 'write the link in the template, like <a href="{{ url }}">',
}
"""What is switched off, and what to do instead."""


def _size(value: Any, seen: dict[int, int] | None = None) -> int:
    """About how many characters ``str(value)`` makes, found without making them.

    A list that holds the same list many times is written out as many times, so each list is
    measured once and counted every time.
    """
    if isinstance(value, str):
        return len(value)
    if isinstance(value, int):
        return value.bit_length() // 3 + 1
    if not isinstance(value, Collection):
        return 25
    seen = {} if seen is None else seen
    if id(value) not in seen:
        seen[id(value)] = 0  # a list inside itself is written as [...]
        total = 2
        for item in value:
            total += _size(item, seen) + 4
            if isinstance(value, Mapping):
                total += _size(value[item], seen)
        seen[id(value)] = total
    return seen[id(value)]


def _printf_size(text: str, values: Any) -> int:
    """At most how many characters ``text % values`` makes."""
    size, each = len(text), _size(values) + _LONGEST_FLOAT
    for options, kind in re.findall(r"%(?:\([^()]*\))?([-+ #0-9.*]*)(.)", text, re.DOTALL):
        if kind == "(" or "*" in options:
            raise ValueError("'%' formats need a plain name and a number as width")
        size += each + sum(map(int, re.findall(r"\d+", options)))
    return size


def _replace_size(text: Any, old: Any, new: Any, count: int | None = None) -> int:
    times = str(text).count(str(old))
    return (times if count is None or count < 0 else min(times, count)) * len(str(new))


def _indent_size(text: str, width: int | str = 4, *_: Any, **__: Any) -> int:
    return (len(text.splitlines()) + 1) * (len(width) if isinstance(width, str) else width)


def _wordwrap_size(text: str, *options: Any, **named: Any) -> int:
    between = named.get("wrapstring", options[2] if len(options) > 2 else None)
    return (len(text) + 1) * len(between or "\n")


def _round_size(number: Any, precision: int = 0, method: str = "common") -> int:
    if abs(precision) > MAX_POWER:
        raise ValueError(f"round() to more than {MAX_POWER} digits is not allowed in templates")
    return 0


def _sum_size(items: Any, attribute: Any = None, start: Any = 0) -> int:
    if not isinstance(start, int | float):
        raise TypeError("sum() only adds numbers in templates; use a loop to put lists together")
    return 0


# How much text (or how long a list) a filter can make out of small arguments. What only adds up
# its arguments is not listed: its result is counted when it is there.
_FILTER_SIZES: dict[str, Callable[..., int]] = {
    "batch": lambda items, linecount, fill_with=None: 8 * linecount,
    "format": lambda text, *values, **named: _printf_size(str(text), named or values),
    "indent": _indent_size,
    "join": lambda items, d="", attribute=None: _size(items) + len(items) * _size(d),
    "replace": _replace_size,
    "round": _round_size,
    "slice": lambda items, slices, fill_with=None: 64 * slices,
    "sum": _sum_size,
    "wordwrap": _wordwrap_size,
}
_NOT_TEXT = frozenset(
    {
        "attr", "batch", "count", "d", "default", "dictsort", "first", "groupby", "items", "join",
        "last", "length", "list", "map", "max", "min", "random", "reject", "rejectattr", "reverse",
        "select", "selectattr", "slice", "sort", "sum", "unique",
    }
)  # fmt: skip
"""Filters that pass values on; every other filter may write its arguments out as text."""


def _switched_off(name: str, instead: str) -> Callable[..., Any]:
    def refuse(*_: Any, **__: Any) -> Any:
        raise ValueError(f"{name} is not available in templates; {instead}")

    return refuse


class _Meter:
    """Counts what one template builds, before it is built, and stops it in time."""

    def __init__(self) -> None:
        self.used: float = 0

    def take(self, size: float) -> None:
        """Count ``size`` characters that are about to be made."""
        self.used += max(size, 0)
        if not self.used <= MAX_TEMPLATE_WORK:  # written so that 'nan' does not pass either
            raise ValueError("it builds too much text, or too long lists")

    def text(self, value: Any) -> Any:
        """Count a value that is about to be written out as text."""
        self.take(_size(value))
        return value

    def made(self, value: Any) -> Any:
        """Count a value that was just made (its parts, if it is a list, were counted before)."""
        if isinstance(value, str):
            self.take(len(value))
        elif isinstance(value, Mapping | list | tuple):
            self.take(8 * len(value))
        return value

    def each(self, items: Iterable[Any]) -> Iterator[Any]:
        """The items of a loop."""
        for item in items:
            self.take(LOOP_STEP)
            yield item

    def concat(self, parts: Iterable[str]) -> str:
        """What a set block, a macro or a block wrote, as one text."""
        return "".join([self.made(part) for part in parts])

    def dumps(self, value: Any, indent: int | str | None = None, **options: Any) -> str:
        """``json.dumps`` for the tojson filter; indented text is counted piece by piece."""
        if indent is None:
            return json.dumps(value, **options)
        if (len(indent) if isinstance(indent, str) else indent) > MAX_INDENT:
            raise ValueError(f"tojson() indents by at most {MAX_INDENT} characters")
        return self.concat(json.JSONEncoder(indent=indent, **options).iterencode(value))

    def binop(self, operator: str, left: Any, right: Any) -> None:
        """Check ``+``, ``*``, ``%`` or ``**`` before it is carried out."""
        if operator == "%":
            if isinstance(left, str):
                self.take(_printf_size(left, right))
        elif operator == "+":
            self.made(left)
            self.made(right)
        elif isinstance(left, int | float) and isinstance(right, int | float):
            _check_number(operator, left, right)
        elif operator == "*":
            for seq, count in ((left, right), (right, left)):
                if isinstance(seq, str | list | tuple) and isinstance(count, int):
                    if len(seq) * count > MAX_RENDERED_CHARS:
                        raise ValueError("this repetition is too large for a template")
                    self.take(len(seq) * count * (1 if isinstance(seq, str) else 8))

    def filter(self, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
        """The filter, with its arguments counted before it runs and its result after."""
        size = _FILTER_SIZES.get(name)
        skip = 1 if hasattr(function, "jinja_pass_arg") else 0  # Jinja's own first argument

        def run(*args: Any, **named: Any) -> Any:
            if name == "join":  # read a generator once, to measure what it gives
                args = (*args[:skip], list(args[skip]), *args[skip + 1 :])
            if name not in _NOT_TEXT:
                for value in (*args[skip:], *named.values()):
                    self.text(value)
            if size is not None:
                self.take(size(*args[skip:], **named))
            return self.made(function(*args, **named))

        # Only the marks Jinja reads: wraps() copies more, and this runs for every filter there is.
        run.__dict__.update(getattr(function, "__dict__", {}))
        return run

    def call(self, function: Any, args: tuple[Any, ...]) -> tuple[Any, ...]:
        """Check a call before it is made. Gives back the arguments to make it with."""
        self.take(CALL_STEP)
        owner, name = getattr(function, "__self__", None), getattr(function, "__name__", "")
        if name in _NO_METHODS and isinstance(owner, str | int):
            _switched_off(f"{name}()", _NO_METHODS[name])()
        if len(args) == 1 and (
            (name == "join" and isinstance(owner, str))
            or (name == "extend" and isinstance(owner, list))
        ):  # a list that is extended while it is read never ends
            args = (self.made(list(args[0])),)
        if name == "join" and isinstance(owner, str):
            self.take(_size(args[0]) + len(args[0]) * len(owner))
        if name == "replace" and isinstance(owner, str):
            self.take(_replace_size(owner, *args))
        return args


def _check_number(operator: str, left: float, right: float) -> None:
    """Refuse numbers so long that working them out takes the computer's memory or time."""
    if operator == "**" and abs(right) > MAX_POWER:
        raise ValueError(f"powers above {MAX_POWER} are not allowed in templates")
    if isinstance(left, int) and isinstance(right, int):
        bits = left.bit_length()
        if (bits * right if operator == "**" else bits + right.bit_length()) > MAX_NUMBER_BITS:
            raise ValueError("this number is too long for a template")


def _bounded_range(*args: int) -> range:
    values = range(*args)
    if len(values) > MAX_TEMPLATE_RANGE:
        raise ValueError(f"range() in templates is limited to {MAX_TEMPLATE_RANGE:,} items")
    return values


@cache
def _sandbox() -> Callable[[], Any]:
    """Makes environments for templates that cannot reach Python and whose work is measured."""
    from jinja2 import StrictUndefined, nodes  # noqa: PLC0415 - lazy (lightweight)
    from jinja2.sandbox import SandboxedEnvironment  # noqa: PLC0415
    from jinja2.utils import Namespace  # noqa: PLC0415
    from jinja2.visitor import NodeTransformer  # noqa: PLC0415

    class QuietNamespace(Namespace):
        """``namespace()`` that does not write out what it holds, which nothing would measure."""

        def __repr__(self) -> str:
            return "<Namespace>"

    def counted(name: str, node: Any) -> Any:
        return nodes.Filter(node, f"count {name}", [], [], None, None, lineno=node.lineno)

    class Count(NodeTransformer):
        """Sends loops, ``~``, slices and written-out lists through the meter: Jinja has no hook
        for them."""

        def visit_For(self, node: Any) -> Any:  # noqa: N802 - the name Jinja calls
            self.generic_visit(node)
            node.iter = counted("each", node.iter)
            return node

        def visit_Concat(self, node: Any) -> Any:  # noqa: N802 - the name Jinja calls
            self.generic_visit(node)
            node.nodes = [counted("text", part) for part in node.nodes]
            return node

        def visit_Getitem(self, node: Any) -> Any:  # noqa: N802 - the name Jinja calls
            self.generic_visit(node)
            return counted("made", node) if isinstance(node.arg, nodes.Slice) else node

        def visit_List(self, node: Any) -> Any:  # noqa: N802 - the name Jinja calls
            self.generic_visit(node)
            return counted("made", node)

        visit_Dict = visit_List  # noqa: N815 - the name Jinja calls

        def visit_Tuple(self, node: Any) -> Any:  # noqa: N802 - the name Jinja calls
            # The names in {% for a, b in x %} are a tuple too, which is filled and not made.
            return self.visit_List(node) if node.ctx == "load" else node

    class BoundedSandbox(SandboxedEnvironment):
        """Jinja2's sandbox with a meter. Made anew for every template that is filled in."""

        intercepted_binops = frozenset({"+", "*", "%", "**"})

        def __init__(self) -> None:
            # Not optimized: that works constants out before the template runs, past the meter.
            super().__init__(autoescape=False, undefined=StrictUndefined, optimized=False)
            self.meter = _Meter()
            self.filters["json"] = lambda v: json.dumps(v, ensure_ascii=False)
            self.filters = {k: self.meter.filter(k, f) for k, f in self.filters.items()}
            for name, instead in _NO_FILTERS.items():
                self.filters[name] = _switched_off(f"the {name} filter", instead)
            for name in ("each", "text", "made"):  # the space keeps templates from using them
                self.filters[f"count {name}"] = getattr(self.meter, name)
            self.globals.update(range=_bounded_range, namespace=QuietNamespace)
            del self.globals["lipsum"]  # filler text of any length
            self.policies["json.dumps_function"] = self.meter.dumps
            self.finalize = self.meter.text
            self.concat = self.meter.concat  # type: ignore[method-assign]  # one per meter

        def to_code(self, template: str) -> Any:
            tree = Count().visit(self.parse(template))
            tree.set_environment(self)
            return self.compile(tree)

        def load(self, template: str) -> Any:
            code, self.meter.used = _compiled(template)
            return self.template_class.from_code(self, code, self.make_globals(None))

        def getattr(self, obj: Any, attribute: str) -> Any:
            # A field called "items" is that field. Jinja would find Python's dict.items first.
            if isinstance(obj, dict) and attribute in obj:
                return obj[attribute]
            return super().getattr(obj, attribute)

        def call_binop(self, context: Any, operator: str, left: Any, right: Any) -> Any:
            self.meter.binop(operator, left, right)
            return super().call_binop(context, operator, left, right)

        def call(self, context: Any, function: Any, /, *args: Any, **named: Any) -> Any:
            args = self.meter.call(function, args)
            result = super().call(context, function, *args, **named)
            if isinstance(result, list):
                self.meter.take(50 * len(result))  # split() makes a new text for each item
            return self.meter.made(result)

        def wrap_str_format(self, value: Any) -> Callable[..., str] | None:
            if super().wrap_str_format(value) is None:
                return None
            return _switched_off(f"{value.__name__}()", _USE_FORMAT)

    return BoundedSandbox


@lru_cache(maxsize=128)
def _compiled(template: str) -> tuple[CodeType, float]:
    """The code Jinja makes of a template, kept because a map fills in the same one for every item,
    and what its meter counted: Jinja works out constants while it makes the code."""
    sandbox = _sandbox()()
    code = sandbox.to_code(template)
    return code, sandbox.meter.used


@cache
def _reader() -> Any:
    """A sandbox that only looks at templates. It fills in none, so all can share it."""
    return _sandbox()()


def names_used(template: str) -> set[str]:
    """The names a template expects to be given. Raises Jinja2's TemplateSyntaxError."""
    from jinja2 import meta  # noqa: PLC0415 - lazy (lightweight)

    sandbox = _reader()
    return set(meta.find_undeclared_variables(sandbox.parse(template))) - set(sandbox.globals)


def render(template: str, variables: Mapping[str, Any], what: str) -> str:
    """Fill a template in Jinja2's sandbox: no access to Python internals, files or imports.

    Output is produced piece by piece and stopped as soon as it passes the size limit; what the
    template builds before that is counted too (``_Meter``).
    """
    from jinja2 import TemplateError  # noqa: PLC0415 - lazy (lightweight)

    parts: list[str] = []
    size = 0
    try:
        for piece in _sandbox()().load(template).generate(**variables):
            size += len(piece)
            if size > MAX_RENDERED_CHARS:
                raise RunError(
                    f"{what} produced more than {MAX_RENDERED_CHARS:,} characters.",
                    "Pass less data into the template.",
                    code="too_large",
                )
            parts.append(piece)
    except TemplateError as exc:
        raise RunError(
            f"{what} could not be filled in: {exc.message or type(exc).__name__}.",
            "Check that every {{ name }} in the template is an input field.",
            code="template",
        ) from None
    except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
        raise RunError(
            f"{what} could not be filled in: {exc}.", "Simplify the template.", code="template"
        ) from None
    except (RecursionError, MemoryError):
        raise RunError(
            f"{what} is too complex to fill in.", "Simplify it.", code="template"
        ) from None
    return "".join(parts)
