"""What a workflow's references and conditions are in Python: ``$classify.category`` becomes
``classify["category"]``.

Two questions decide how a value is written. Can it be null? Then ``get()`` reads it, which passes
null on as Texo Flow does. Did its step run at all? A branch may have led past it, so its name may
stand for nothing: ``Scope.ran`` answers that from the conditions both steps stand under.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from texoflow.compile.expr import _LITERAL_NAMES, Expr, _chain
from texoflow.compile.plan import Plan
from texoflow.export.code import Code, Expression, Text, call, flat, listing, literal, quoted
from texoflow.export.code import mapping as dictionary
from texoflow.spec.common import Ref, parse_ref
from texoflow.spec.fields import FieldSpec, object_of
from texoflow.spec.nodes import BranchNode

Guard = frozenset[tuple[str, str]] | None
"""When a step runs: always (None), or when one of these branches chose this target."""


def certain(spec: FieldSpec | None) -> FieldSpec | None:
    """The type, if a value of it can never be null; else None (nothing is sure about it)."""
    if spec is None or spec.kind == "any" or not (spec.required or spec.default is not None):
        return None
    return spec


def already_filled(have: FieldSpec | None, want: FieldSpec) -> bool:
    """Whether filling in the defaults of ``want`` changes no value of the type ``have``.

    It also puts the fields in the order of ``want``, which a model gets to see.
    """
    kind = have.kind if have is not None else "any"
    if want.default is not None and not want.required and certain(have) is None:
        return False  # null means that the default counts
    if want.properties is None and want.items is None:
        return want.kind != "integer" or kind == "integer"  # 3.0 becomes 3
    if have is None or kind != want.kind:
        return kind != "any"  # what cannot fit stays as it is
    if want.items is not None:
        return already_filled(have.items, want.items)
    wanted, present = want.properties or {}, have.properties or {}
    left_out = [spec for name, spec in wanted.items() if name not in present]
    return (
        bool(present)
        and list(present) == [name for name in wanted if name in present]
        and all(spec.default is None for spec in left_out)
        and all(already_filled(spec, wanted[name]) for name, spec in present.items())
    )


@dataclass(frozen=True)
class Value:
    """Something the written code can name."""

    expression: Expression
    type: FieldSpec | None = None
    """Its type, when it is known and the value cannot be null."""
    fields: Mapping[str, Value] | None = None
    """For an object put together on the spot: its parts, which can be used directly."""

    @property
    def code(self) -> str:
        return flat(self.expression)

    def at(self, path: tuple[str, ...]) -> Value:
        """What lies at ``path`` inside this value."""
        value = self
        for index, part in enumerate(path):
            if value.fields is not None and part in value.fields:
                value = value.fields[part]
                continue
            kind = value.type.kind if value.type is not None else None
            if value.type is None or not (
                (kind == "object" and (not value.type.properties or part in value.type.properties))
                or (kind == "array" and part.isdigit())
            ):
                rest = [Text(name) for name in path[index:]]
                return Value(call("get", value.expression, *rest))
            key = str(int(part)) if kind == "array" else quoted(part)
            inner = value.type.inside(part)
            value = Value(Code(f"{value.code}[{key}]"), certain(inner))
        return value


@dataclass
class Step:
    """How a finished step's result can be used."""

    value: Value
    variable: str | None = None
    """The variable that holds it, if there is one."""
    only: str | None = None
    """When the variable holds only this field of the result (``text``)."""
    may_lack: frozenset[str] = frozenset()
    """Fields that the result only has if a branch led to their step. Without, they are null."""


@dataclass
class Scope:
    """What the code at one place can see, and under which condition it runs."""

    path: str
    """Names this graph within the workflow: "" or "review_loop." for the inside of a loop."""
    plan: Plan
    steps: dict[str, Step] = field(default_factory=dict)
    guards: dict[str, Guard] = field(default_factory=dict)
    guard: Guard = None
    """The condition the code being written now stands under."""
    outer: Scope | None = None
    single: bool = False
    """The one step of a map, called ``node``. It cannot read itself: ``$node`` is one outside."""
    inputs: Value | None = None
    item: Value | None = None
    loop: Value | None = None
    notes: Notes | None = None

    def work_out_guards(self) -> None:
        """Find out, for every step of this graph, when it runs."""
        for step_id in self.plan.order:
            node = self.plan.nodes[step_id]
            found: set[tuple[str, str]] = set()
            always = not node.preds
            for pred in node.preds:
                if pred in node.branches:
                    found.add((pred, step_id))
                elif (guard := self.guards[pred]) is None:
                    always = True
                else:
                    found |= guard
            self.guards[step_id] = None if always else self._simplified(found)

    def targets(self, branch: str) -> frozenset[str] | None:
        """All a branch can choose, if it always chooses something."""
        spec = self.plan.nodes[branch].spec
        if not isinstance(spec, BranchNode) or spec.default is None:
            return None
        return frozenset({spec.default, *(case.goto for case in spec.cases)})

    def _simplified(self, atoms: set[tuple[str, str]]) -> Guard:
        """Where every way out of a branch leads here, only the branch itself has to run."""
        for branch in sorted({branch for branch, _ in atoms}):
            targets = self.targets(branch)
            if targets is not None and targets <= {t for b, t in atoms if b == branch}:
                above = self.guards[branch]
                if above is None:
                    return None
                return self._simplified({a for a in atoms if a[0] != branch} | above)
        return frozenset(atoms)

    def implies(self, guard: Guard, other: Guard) -> bool:
        """Whether ``other`` holds wherever ``guard`` does."""
        if other is None:
            return True
        if guard is None:
            return False
        return all(
            atom in other
            or (self.guards[atom[0]] is not None and self.implies(self.guards[atom[0]], other))
            for atom in guard
        )

    def ran(self, step_id: str) -> bool:
        """Whether a step has certainly run when the code being written now runs."""
        return self.implies(self.guard, self.guards[step_id])

    def condition(self, guard: Guard) -> str:
        """The condition as Python: ``triage == "approve"``."""
        chosen: dict[str, list[str]] = {}
        order = {step_id: index for index, step_id in enumerate(self.plan.order)}
        for branch, target in sorted(guard or (), key=lambda a: (order[a[0]], order[a[1]])):
            chosen.setdefault(branch, []).append(target)
        parts = []
        for branch, targets in chosen.items():
            variable = self.steps[branch].variable or branch
            self.use(branch)
            if not self.ran(branch):
                self.may_be_unset(branch)
            names = ", ".join(quoted(target) for target in targets)
            one = len(targets) == 1
            parts.append(f"{variable} == {names}" if one else f"{variable} in ({names})")
        return " or ".join(parts)

    def use(self, step_id: str) -> None:
        if self.notes is not None:
            self.notes.used.add(self.path + step_id)

    def may_be_unset(self, step_id: str) -> None:
        if self.notes is not None:
            self.notes.may_be_unset.add(self.path + step_id)

    # ------------------------------------------------------------ references

    def reference(self, ref: Ref) -> Value:
        """What a reference stands for here."""
        fixed = {"inputs": self.inputs, "item": self.item, "loop": self.loop}
        if ref.root in fixed:
            value = fixed[ref.root]
            if value is None:  # pragma: no cover - the compiler refuses such a reference
                raise ValueError(f"{ref} cannot be used here.")
            return value.at(ref.path)
        scope: Scope | None = self
        while scope is not None and (scope.single or ref.root not in scope.plan.nodes):
            scope = scope.outer
        if scope is None:  # pragma: no cover - the compiler refuses such a reference
            raise ValueError(f"There is no step for {ref}.")
        return scope._step(ref)

    def result(self) -> Value:
        """What the one step of a map gave."""
        return self._step(Ref("node"))

    def _step(self, ref: Ref) -> Value:
        """What a step gave, or None where the step may have been left out."""
        step = self.steps[ref.root]
        self.use(ref.root)
        if self.ran(ref.root):
            return step.value.at(ref.path)
        if step.variable is not None and step.only in {None, *ref.path[:1]}:
            self.may_be_unset(ref.root)
            rest = ref.path if step.only is None else ref.path[1:]
            if rest and rest[0] in step.may_lack:
                found = Value(Code(f"({step.variable} or {{}}).get({quoted(rest[0])})"))
                return found.at(rest[1:])
            return Value(Code(step.variable)).at(rest)
        condition = self.condition(self.guards[ref.root])
        return Value(Code(f"({step.value.at(ref.path).code} if {condition} else None)"))

    def value(self, value: Any) -> Value:
        """An input value of a step: a reference, plain data, or data with references in it."""
        if isinstance(value, str):
            if value.startswith("$$"):
                value = value[1:]
            elif (ref := parse_ref(value)) is not None:
                return self.reference(ref)
            return Value(Text(value), FieldSpec(type="string"))
        if isinstance(value, Mapping):
            fields = {str(key): self.value(item) for key, item in value.items()}
            types = {key: item.type or FieldSpec() for key, item in fields.items()}
            code = dictionary((key, item.expression) for key, item in fields.items())
            return Value(code, object_of(types), fields)
        if isinstance(value, list):
            items = [self.value(item) for item in value]
            return Value(listing(item.expression for item in items), FieldSpec(type="array"))
        kind = {bool: "boolean", int: "integer", float: "number"}.get(type(value))
        return Value(literal(value), FieldSpec.model_validate({"type": kind}) if kind else None)

    # ------------------------------------------------------------ conditions

    def test(self, expr: Expr) -> str:
        """A condition as Python. It has to give true or false, as in Texo Flow."""
        written = self._expression(expr.tree.body)
        if written.boolean:
            return written.text
        return flat(call("is_true", Code(written.text), Text(expr.source)))

    def _expression(  # noqa: PLR0911 - one return per kind of condition
        self, node: ast.expr
    ) -> _Written:
        """One part of a condition as Python."""
        chain = _chain(node)
        if chain is not None and chain[0] not in _LITERAL_NAMES:
            value = self.reference(Ref(chain[0], chain[1]))
            kind = value.type.kind if value.type is not None else "any"
            return _Written(value.code, _ATOM, kind == "boolean", open=kind == "any")
        if isinstance(node, ast.Name):
            return _constant(_LITERAL_NAMES[node.id])
        if isinstance(node, ast.Constant):
            return _constant(node.value)
        if isinstance(node, ast.List | ast.Tuple):
            inside = ", ".join(self._expression(item).text for item in node.elts)
            return _Written(f"[{inside}]", _ATOM, boolean=False)
        if isinstance(node, ast.BoolOp):
            word, level = (" and ", _AND) if isinstance(node.op, ast.And) else (" or ", _OR)
            parts = [self._expression(item) for item in node.values]
            text = word.join(part.within(level + 1) for part in parts)
            return _Written(text, level, all(part.boolean for part in parts))
        if isinstance(node, ast.UnaryOp):
            inner = self._expression(node.operand)
            if isinstance(node.op, ast.USub):
                return _Written(f"-{inner.within(_ATOM)}", _ATOM, boolean=False)
            if isinstance(node.operand, ast.Compare) and len(node.operand.ops) == 1:
                opposite = _OPPOSITE.get(type(node.operand.ops[0]))
                if opposite is not None:
                    turned = ast.Compare(node.operand.left, [opposite()], node.operand.comparators)
                    return self._comparison(turned)
            return _Written(f"not {inner.within(_COMPARE)}", _NOT, boolean=True)
        if isinstance(node, ast.Compare):
            return self._comparison(node)
        raise TypeError(f"{type(node).__name__} is not part of a condition.")  # pragma: no cover

    def _comparison(self, node: ast.Compare) -> _Written:
        """A comparison as Python, written as a person would: ``is None``, ``not ok``."""
        operands = [self._expression(item) for item in (node.left, *node.comparators)]
        if len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq | ast.NotEq):
            left, right = operands
            if right.text in {"True", "False"} and left.boolean:
                positive = (right.text == "True") == isinstance(node.ops[0], ast.Eq)
                if positive:
                    return left
                return _Written(f"not {left.within(_COMPARE)}", _NOT, boolean=True)
        text = operands[0].within(_COMPARE + 1)
        for op, left, right in zip(node.ops, operands, operands[1:], strict=False):
            word = _WORDS[type(op)]
            shown = right.within(_COMPARE + 1)
            if word in {"==", "!="} and {left.text, right.text} & {"None", "True", "False"}:
                word = "is" if word == "==" else "is not"
                if left.open and shown != "None":  # 1 equals true, but it is not the same
                    word, shown = f"{word[2:]} in".strip(), f"({shown},)"
            text += f" {word} {shown}"
        return _Written(text, _COMPARE, boolean=True)


@dataclass
class Notes:
    """What writing the code brought to light, for writing it once more, better."""

    used: set[str] = field(default_factory=set)
    """Steps whose result is needed: the others get no variable."""
    may_be_unset: set[str] = field(default_factory=set)
    """Steps whose variable is read where the step may not have run: it starts as None."""


_OR, _AND, _NOT, _COMPARE, _ATOM = 1, 2, 3, 4, 6
_WORDS: dict[type[ast.cmpop], str] = {
    ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
    ast.In: "in", ast.NotIn: "not in",
}  # fmt: skip
_OPPOSITE: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
}  # fmt: skip


@dataclass(frozen=True)
class _Written:
    """A part of a condition: its text, how tightly it binds, and whether it is true or false."""

    text: str
    level: int
    boolean: bool
    open: bool = False
    """Whether nobody knows which kind of value it is."""

    def within(self, level: int) -> str:
        """In brackets, where it would otherwise fall apart."""
        return f"({self.text})" if self.level < level else self.text


def _constant(value: Any) -> _Written:
    text = quoted(value) if isinstance(value, str) else repr(value)
    if isinstance(value, float) and math.isinf(value):  # 1e999, which repr writes as a name
        text = f'float("{value}")'
    return _Written(text, _ATOM, isinstance(value, bool))
