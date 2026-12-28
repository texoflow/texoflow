"""Turns a compiled workflow into the body of ``async def run(...)``.

Steps are written in the order in which they can run. Those that can run at the same time and
have to wait for something (a model, a tool, a web address) go into one ``together(...)``. Steps
behind a branch stand in an ``if``. A loop becomes a small function with a ``for`` in it.
"""

from __future__ import annotations

import keyword
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from texoflow.compile.plan import Plan, PlanNode
from texoflow.export.code import (
    INDENT,
    WIDTH,
    Before,
    Code,
    Expression,
    Group,
    Names,
    Text,
    call,
    comment,
    docstring,
    flat,
    lay_out,
    listing,
    literal,
    mapping,
    one_line,
    quoted,
)
from texoflow.export.material import Material, assignment, schemas
from texoflow.export.values import Guard, Notes, Scope, Step, Value, already_filled, certain
from texoflow.spec.agent import AgentBody
from texoflow.spec.common import Permissions, Ref
from texoflow.spec.fields import FieldSpec, object_of
from texoflow.spec.nodes import (
    AgentNode,
    BranchNode,
    HttpNode,
    HumanApprovalNode,
    InputNode,
    LlmNode,
    LoopNode,
    MapNode,
    MergeNode,
    OutputNode,
    ParallelNode,
    RouterNode,
    ToolNode,
    TransformNode,
)

_AT_ONCE = (InputNode, OutputNode, ParallelNode, MergeNode, TransformNode, BranchNode)
"""Steps that are plain Python: nothing to wait for."""
_PLACE = re.compile(r"\{\{\s*([A-Za-z_]\w*(?:\.\w+)*)\s*\}\}")
_BOOLEAN, _TEXT, _NUMBER = (FieldSpec(type=t) for t in ("boolean", "string", "integer"))


@dataclass
class Work:
    """A step that has to be waited for."""

    expression: Expression
    """The call to wait for (without ``await``)."""
    type: FieldSpec | None = None
    only: str | None = None
    """The result holds only this field of what the step gives in Texo Flow."""
    before: list[str] = field(default_factory=list)
    """Functions the call uses. They do nothing by themselves."""
    first: list[str] = field(default_factory=list)
    """Lines that do a part of the work before the call: then this step cannot share a line."""


class FlowWriter:
    """Writes the steps of one workflow."""

    def __init__(
        self,
        material: Material,
        permissions: Permissions,
        *,
        known: Notes | None,
        time_limit: float | None,
    ) -> None:
        self.material = material
        self.names: Names = material.names
        self.permissions = permissions
        self.known = known
        """What the last time showed; None the first time, when everything counts as needed."""
        self.notes = Notes()
        self.time_limit = time_limit

    # ------------------------------------------------------------ the graph

    def body(
        self, plan: Plan, inputs: Value, indent: str, declared: Mapping[str, FieldSpec]
    ) -> list[str]:
        """The steps, and the ``return`` with the outputs of the workflow."""
        scope = Scope("", plan, inputs=inputs, notes=self.notes)
        lines = self.graph(scope, indent)
        setters = {
            key: step_id
            for step_id, node in plan.nodes.items()
            if isinstance(node.spec, OutputNode)
            for key in node.spec.values
        }
        scope.guard = None
        outputs: list[tuple[str, Expression]] = []
        for key, source in plan.outputs.items():
            in_step = key in setters
            value = scope.reference(Ref(setters[key], (key,))) if in_step else scope.value(source)
            default = declared[key].default
            may_be_null = value.type is None or value.type.kind == "any"
            if default is not None and may_be_null:
                filled = call("or_default", value.expression, literal(default))
                outputs.append((key, filled))
            else:
                outputs.append((key, value.expression))
        return [*lines, lay_out(mapping(outputs), indent=indent, before="return ")]

    def graph(self, scope: Scope, indent: str) -> list[str]:
        """Every step of a graph, those under one condition together."""
        scope.work_out_guards()
        for step_id in scope.plan.order:
            scope.steps[step_id] = Step(Value(Code("None")), self.names.new(step_id))
        lines: list[str] = []
        first_condition: int | None = None
        chain: tuple[str, frozenset[str]] | None = None
        left = list(scope.plan.order)
        while left:
            waiting = self._ready(scope, left)
            guard = next((g for s in waiting if (g := scope.guards[s]) is None), None)
            if all(scope.guards[step_id] is not None for step_id in waiting):
                guard = scope.guards[waiting[0]]
            inner = indent if guard is None else indent + INDENT
            block: list[str] = []
            while batch := self._batch(scope, left, guard):
                scope.guard = guard
                for step_id in batch:
                    left.remove(step_id)
                block += self.steps(batch, scope, inner)
            scope.guard = None
            if guard is None:
                lines += block
                chain = None if block else chain
                continue
            if block:
                if first_condition is None:
                    first_condition = len(lines)
                head, chain = self._head(scope, guard, chain)
                lines += [f"{indent}{head}", *block]
        unset = [
            scope.steps[step_id].variable or ""
            for step_id in scope.plan.order
            if self.known and scope.path + step_id in self.known.may_be_unset
        ]
        if unset and first_condition is not None:
            lines.insert(first_condition, f"{indent}{' = '.join(unset)} = None")
        return lines

    @staticmethod
    def _ready(scope: Scope, left: list[str]) -> list[str]:
        return [s for s in left if not any(p in left for p in scope.plan.nodes[s].preds)]

    def _batch(self, scope: Scope, left: list[str], guard: Guard) -> list[str]:
        """The next steps under this condition: plain ones first, then all that have to wait."""
        ready = [s for s in self._ready(scope, left) if scope.guards[s] == guard]
        kinds = {s: scope.plan.nodes[s].spec for s in ready}
        plain = [s for s in ready if isinstance(kinds[s], _AT_ONCE)]
        work = [s for s in ready if not isinstance(kinds[s], HumanApprovalNode)]
        # A person is asked alone, when nothing else is going on.
        return plain or work or ready[:1]

    @staticmethod
    def _head(
        scope: Scope, guard: Guard, chain: tuple[str, frozenset[str]] | None
    ) -> tuple[str, tuple[str, frozenset[str]] | None]:
        """``if``, ``elif`` or ``else``, and what the next condition may go on from."""
        branches = {branch for branch, _ in guard or ()}
        condition = scope.condition(guard)
        if len(branches) != 1:
            return f"if {condition}:", None
        branch = branches.pop()
        here = frozenset(target for _, target in guard or ())
        if chain is None or chain[0] != branch or chain[1] & here:
            return f"if {condition}:", (branch, here)
        seen = chain[1] | here
        if seen == scope.targets(branch) and scope.ran(branch):
            return "else:", (branch, seen)
        return f"elif {condition}:", (branch, seen)

    # ------------------------------------------------------------ steps

    def steps(self, batch: list[str], scope: Scope, indent: str) -> list[str]:
        """These steps, which do not depend on each other."""
        lines: list[str] = []
        nodes = [scope.plan.nodes[step_id] for step_id in batch]
        for node in nodes:
            if isinstance(node.spec, _AT_ONCE):
                lines += self._described(node, self.plain(node, scope, indent), indent)
        if isinstance(nodes[0].spec, HumanApprovalNode):
            return self._described(nodes[0], self.approval(nodes[0], scope, indent), indent)
        work = [node for node in nodes if not isinstance(node.spec, _AT_ONCE)]
        if len(work) == 1:
            done = self.work(work[0], scope, indent, alone=True)
            name = self._keep(work[0], scope, done)
            before = f"{name} = await " if name else "await "
            call_line = lay_out(done.expression, indent=indent, before=before)
            return self._described(work[0], [*done.before, *done.first, call_line], indent)
        if work:
            all_done = [self.work(node, scope, indent, alone=False) for node in work]
            kept = [self._keep(n, scope, w) or "_" for n, w in zip(work, all_done, strict=True)]
            for node, done in zip(work, all_done, strict=True):
                lines += [*self._comment(node, indent), *done.before]
            names = "" if set(kept) == {"_"} else f"{', '.join(kept)} = "
            if len(indent) + len(names) + len("await together(") > WIDTH:
                inside = "\n".join(f"{indent}{INDENT}{name}," for name in kept)
                names = f"(\n{inside}\n{indent}) = "
            calls = call("together", *(done.expression for done in all_done))
            lines.append(
                f"{indent}{names}" + lay_out(calls, indent=indent, before="await ")[len(indent) :]
            )
        return lines

    def _keep(self, node: PlanNode, scope: Scope, done: Work) -> str | None:
        """Note where a step's result is. Its variable, if anything uses the result."""
        name = scope.steps[node.id].variable or node.id
        scope.steps[node.id] = self._held(name, done.type, done.only)
        return name if self._needed(scope, node.id) else None

    @staticmethod
    def _held(name: str, spec: FieldSpec | None, only: str | None) -> Step:
        if only is None:
            return Step(Value(Code(name), certain(spec)), name)
        inner = Value(Code(name), certain(spec.inside(only)) if spec else None)
        whole = Value(mapping([(only, Code(name))]), spec, {only: inner})
        return Step(whole, name, only)

    def _needed(self, scope: Scope, step_id: str) -> bool:
        return self.known is None or scope.path + step_id in self.known.used

    @staticmethod
    def _comment(node: PlanNode, indent: str) -> list[str]:
        return comment(node.spec.description, indent) if node.spec.description else []

    def _described(self, node: PlanNode, lines: list[str], indent: str) -> list[str]:
        return [*self._comment(node, indent), *lines] if lines else []

    # ------------------------------------------------------------ plain steps

    def plain(self, node: PlanNode, scope: Scope, indent: str) -> list[str]:
        """A step without anything to wait for."""
        spec = node.spec
        name = scope.steps[node.id].variable or node.id
        if isinstance(spec, InputNode):
            scope.steps[node.id] = Step(scope.inputs or Value(Code("{}")))
        elif isinstance(spec, OutputNode):
            scope.steps[node.id] = Step(scope.value(dict(spec.values)))
        elif isinstance(spec, ParallelNode) and not isinstance(spec.input, dict | list):
            scope.steps[node.id] = Step(scope.value(spec.input))
        elif not self._needed(scope, node.id):
            return []
        elif isinstance(spec, BranchNode):
            return self.branch(node, spec, scope, indent)
        elif isinstance(spec, MergeNode):
            return self.merge(node, spec, scope, indent)
        elif isinstance(spec, TransformNode) and spec.template is not None:
            text = self.filled(spec.template, spec.input, scope, f"{node.id}_text", untrusted=False)
            scope.steps[node.id] = self._held(name, node.output_type, "text")
            return [assignment(name, text, indent)]
        else:
            given = spec.set if isinstance(spec, TransformNode) else cast(ParallelNode, spec).input
            value = scope.value(given)
            scope.steps[node.id] = Step(Value(Code(name), value.type), name)
            return [assignment(name, value.expression, indent)]
        return []

    def branch(self, node: PlanNode, spec: BranchNode, scope: Scope, indent: str) -> list[str]:
        """The choice is kept as text: the name of the step it leads to."""
        name = scope.steps[node.id].variable or node.id
        lines = []
        for index, (case, expr) in enumerate(zip(spec.cases, node.exprs, strict=True)):
            word = "elif" if index else "if"
            lines += [f"{indent}{word} {scope.test(expr)}:"]
            lines += [f"{indent}{INDENT}{name} = {quoted(case.goto)}"]
        default = quoted(spec.default) if spec.default else "None"
        lines += [f"{indent}else:", f"{indent}{INDENT}{name} = {default}"]
        chosen = FieldSpec(type="string", required=spec.default is not None)
        scope.steps[node.id] = self._held(name, object_of({"goto": chosen}), "goto")
        return lines

    def merge(self, node: PlanNode, spec: MergeNode, scope: Scope, indent: str) -> list[str]:
        """The results of the steps before, without those a branch led past."""
        name = scope.steps[node.id].variable or node.id
        here = scope.guard
        as_list = spec.mode == "list"
        preds = list(node.preds) if as_list else sorted(node.preds)
        guards: dict[str, Guard] = {
            p: frozenset({(p, node.id)}) if p in node.branches else scope.guards[p] for p in preds
        }
        always = [p for p in preds if scope.implies(here, guards[p])]
        types = {p: scope.reference(Ref(p)).type or FieldSpec() for p in always}
        if len(always) == len(preds):
            found = [(p, scope.reference(Ref(p)).expression) for p in preds]
            value: Expression = (
                Group("[", tuple(("", item) for _, item in found), "]")
                if as_list
                else mapping(found)
            )
            lines = [assignment(name, value, indent)]
        else:
            lines = [f"{indent}{name} = {'[]' if as_list else '{}'}"]
            for pred in preds:
                sure = pred in always
                condition = "" if sure else scope.condition(guards[pred])
                scope.guard = here if sure else guards[pred]
                whole = scope.reference(Ref(pred)).expression
                scope.guard = here
                deeper = indent if sure else indent + INDENT
                lines += [] if sure else [f"{indent}if {condition}:"]
                if as_list:
                    lines.append(lay_out(call(f"{name}.append", whole), indent=deeper))
                else:
                    lines.append(assignment(f"{name}[{quoted(pred)}]", whole, deeper))
        if as_list:
            scope.steps[node.id] = Step(Value(Code(name), FieldSpec(type="array")), name)
            return lines
        may_lack = frozenset(preds) - set(always)
        fields = {pred: Value(Code(f"{name}.get({quoted(pred)})")) for pred in may_lack}
        whole_value = Value(Code(name), object_of(types), fields or None)
        scope.steps[node.id] = Step(whole_value, name)
        return lines

    def approval(self, node: PlanNode, scope: Scope, indent: str) -> list[str]:
        """Ask a person. After a no the run ends, unless the workflow says to go on."""
        spec = cast(HumanApprovalNode, node.spec)
        value = scope.value(spec.input)
        message = spec.message or spec.description or f"Approve the result of '{node.id}'?"
        ask = call("is_approved", Code("approver"), Text(message), value.expression)
        lines = []
        name = scope.steps[node.id].variable or node.id
        now = "asyncio.get_running_loop().time()"
        left = self.names.new("left") if self.time_limit is not None else None
        if left:
            lines.append(f"{indent}{left} = (limit.when() or 0) - {now}")
            lines.append(f"{indent}limit.reschedule(None)  # a person may take their time")
        if spec.on_reject == "stop":
            lines.append(lay_out(ask, indent=indent, before="if not await ", after=":"))
            why = Text(f"A person said no at '{node.id}'. Nothing after it was run.")
            lines.append(lay_out(call("Stopped", why), indent=indent + INDENT, before="raise "))
            approved = Value(Code("True"), _BOOLEAN)
        else:
            before = f"{name} = await " if self._needed(scope, node.id) else "await "
            lines.append(lay_out(ask, indent=indent, before=before))
            approved = Value(Code(name), _BOOLEAN)
        if left:
            lines.append(f"{indent}limit.reschedule({now} + {left})")
        fields = {"approved": approved, "value": value}
        whole = mapping((key, item.expression) for key, item in fields.items())
        types = {key: item.type or FieldSpec() for key, item in fields.items()}
        # This file has no place for a note, so there never is one.
        fields["note"] = Value(Code("None"))
        step = Step(Value(whole, object_of(types), fields))
        if spec.on_reject != "stop":
            step = Step(step.value, name, "approved")
        scope.steps[node.id] = step
        return lines

    # ------------------------------------------------------------ steps to wait for

    def work(self, node: PlanNode, scope: Scope, indent: str, *, alone: bool) -> Work:
        """A step that has to be waited for, with its retries, time limit and second model."""
        retry = node.spec.retry
        times = retry.attempts if retry else 1
        timeout = node.spec.timeout_s
        # The request itself keeps an http step's time limit.
        own_limit = None if isinstance(node.spec, HttpNode) else timeout
        spare = node.fallback if node.fallback and self.material.reaches(node.fallback) else None
        if times == 1 and own_limit is None and spare is None:
            return self._write(node, scope, indent, alone=alone, model=None)
        model = self.names.new("model") if spare is not None else None
        done = self._write(node, scope, indent, alone=False, model=model)
        step: Expression = Before(f"lambda {model}: " if model else "lambda: ", done.expression)
        if isinstance(done.expression, Group) and not done.expression.parts and model is None:
            step = Code(done.expression.opening.removesuffix("("))
        models = [m for m in (node.model, spare) if m is not None] if model else []
        done.expression = call(
            "with_retries",
            step,
            *(Text(self.material.model(m)) for m in models),
            times=literal(times) if times > 1 else None,
            wait=literal(retry.backoff_s) if retry and times > 1 and retry.backoff_s != 1 else None,
            timeout=literal(own_limit) if own_limit is not None else None,
            functions=Code("Functions()") if self._runs_functions(node) else None,
        )
        return done

    def _write(  # noqa: PLR0911 - one return per kind of step
        self, node: PlanNode, scope: Scope, indent: str, *, alone: bool, model: str | None
    ) -> Work:
        """The code of one step that has something to wait for."""
        spec = node.spec
        if isinstance(spec, LlmNode):
            return self.question(node, spec, scope, model)
        if isinstance(spec, AgentNode):
            return self.agent(node, spec, scope, model)
        if isinstance(spec, RouterNode):
            return self.router(node, spec, scope, indent, alone=alone)
        if isinstance(spec, ToolNode):
            return self.tool(node, spec, scope)
        if isinstance(spec, HttpNode):
            return self.request(node, spec, scope)
        if isinstance(spec, MapNode):
            return self.each(node, spec, scope, indent)
        return self.loop(node, cast(LoopNode, spec), scope, indent)

    def _runs_functions(self, node: PlanNode) -> bool:
        """Whether a step runs plain Python functions, which cannot be stopped."""
        config = self.material.runtime.project.config.tools
        library = self.material.runtime.project.agents()

        def stoppable(name: str) -> bool:
            return config[name].function == "texoflow.tools:fetch_url"

        def by_agent(agent: AgentBody) -> bool:
            return any(not stoppable(name) for name in agent.tools) or any(
                by_agent(library[key].model) for key in agent.delegates
            )

        if isinstance(node.spec, ToolNode):
            return not stoppable(node.spec.tool)
        agents = [*node.agents.values(), *([node.agent] if node.agent else [])]
        inside = node.body.nodes.values() if node.body else ()
        return any(map(by_agent, agents)) or any(map(self._runs_functions, inside))

    def question(self, node: PlanNode, spec: LlmNode, scope: Scope, model: str | None) -> Work:
        """``llm``: one question to a model."""
        if node.model is None:  # pragma: no cover - the compiler resolves every model
            raise ValueError(f"Step '{node.id}' has no model.")
        untrusted = node.untrusted_input
        prompt = self.prompt(node, spec, scope)
        key = Code(model) if model else Text(self.material.model(node.model))
        form = schemas(spec.output_schema) if spec.output_schema is not None else None
        system: Expression | None = None
        if spec.system:
            text = self.material.runtime.text(spec.system)
            wish = f"{node.id}_system"
            if untrusted:
                system = Code("UNTRUSTED_NOTE")
                if text:
                    constant = self.material.text(text.rstrip(), wish)
                    system = Code('f"{' + constant.text + '}\\n\\n{UNTRUSTED_NOTE}"')
            elif text:
                system = self.material.text(text, wish)
        elif untrusted:
            system = Code("UNTRUSTED_NOTE")
        answer = self.material.constant(f"{node.id}_answer", form.sent) if form else None
        check = (
            self.material.constant(f"{node.id}_check", form.check) if form and form.check else None
        )
        arguments = [Code(f"models[{flat(key)}]"), prompt, *([answer] if answer else [])]
        expression = call(
            "ask_for_json" if form else "ask",
            *arguments,
            system=system,
            temperature=literal(spec.temperature) if spec.temperature else None,
            check=check,
        )
        return Work(expression, node.output_type, None if form else "text")

    def prompt(self, node: PlanNode, spec: LlmNode, scope: Scope) -> Expression:
        text = self.material.runtime.text(spec.prompt)
        wish = f"{node.id}_prompt"
        if "{{" in text or "{%" in text:
            return self.filled(text, spec.input, scope, wish, untrusted=node.untrusted_input)
        value = scope.value(spec.input).expression
        constant = self.material.text(text, wish)
        if spec.input is None:
            return constant
        function = "with_untrusted_input" if node.untrusted_input else "with_input"
        return call(function, constant, value)

    def filled(
        self, template: str, given: Any, scope: Scope, wish: str, *, untrusted: bool
    ) -> Expression:
        """A template with its values. One that only names values needs no template engine."""
        value = scope.value(given)
        simple = self._simple(template, value, untrusted=untrusted)
        if simple is None:
            whole = value.expression
            function = "render_untrusted" if untrusted else "render"
            known = value.type.properties if value.type is not None else None
            empty = sorted(scope.may_lack(given) - set(known or {}))  # null if they are missing
            return call(
                function,
                self.material.text(template, wish),
                whole,
                *([listing(Text(name) for name in empty)] if empty else []),
            )
        text, places = simple
        if not places:
            return self.material.text(text, wish)
        names = {name for name, code in places.items() if name == code}
        if len(names) == len(places):
            line = f"f{quoted(text)}"
            if len(line) <= WIDTH - 20 and "\n" not in text:
                return Code(line)
        constant = self.material.text(text, wish)
        return call(f"{constant.text}.format", **{n: Code(c) for n, c in places.items()})

    @staticmethod
    def _simple(
        template: str, value: Value, *, untrusted: bool
    ) -> tuple[str, dict[str, str]] | None:
        """The template for ``str.format`` and what to fill in, if it only names values."""
        text = re.sub(r"\r\n?", "\n", template).removesuffix("\n")  # what Jinja does to it
        parts = _PLACE.split(text)
        plain = "".join(parts[::2])
        if any(sign in plain for sign in ("{{", "{%", "{#", "}}")) or any(map(_odd, parts[1::2])):
            return None
        fields = value.fields
        if fields is None and value.type is not None and value.type.kind == "object":
            fields = {name: value.at((name,)) for name in value.type.properties or {}}
        kind = value.type.kind if value.type is not None else "any"
        roots = {"input": value, **(fields or {})}
        if not fields and kind in {"any", "object"}:
            roots = {}  # it may have fields of any name, "input" too
        out: list[str] = []
        places: dict[str, str] = {}
        for index, part in enumerate(parts):
            if index % 2 == 0:
                out.append(part.replace("{", "{{").replace("}", "}}"))
                continue
            root, *path = part.split(".")
            start = roots.get(root)
            if start is None:
                return None
            found = start.at(tuple(path))
            if path and found.type is None:  # Jinja refuses what is missing; get() does not
                return None
            code = found.code
            if untrusted:
                if found.type is None or found.type.kind != "string":
                    return None
                code = flat(call("wrap", found.expression, Text("input")))
            name = part.replace(".", "_")
            if code.isidentifier() and not keyword.iskeyword(code):
                name = code
            elif keyword.iskeyword(name):  # a field may be called "class"
                name += "_"
            if places.setdefault(name, code) != code:
                return None
            out.append(f"{{{name}}}")
        return "".join(out), places

    def agent(self, node: PlanNode, spec: AgentNode, scope: Scope, model: str | None) -> Work:
        """``agent``: a worker with its own instructions, and perhaps tools."""
        if node.agent is None:  # pragma: no cover - the compiler resolves every agent
            raise ValueError(f"Step '{node.id}' has no agent.")
        name = spec.agent if isinstance(spec.agent, str) else f"{node.id}_agent"
        constant = self.material.agent(node.agent, name, (self.permissions,))
        expression = call(
            "run_agent",
            Code("models"),
            constant,
            self._given(scope.value(spec.input), node.agent, name),
            model=Code(model) if model else None,
            untrusted=Code("True") if node.untrusted_input else None,
        )
        return Work(expression, node.output_type)

    def _given(self, value: Value, agent: AgentBody, name: str) -> Expression:
        """An agent's input, with the defaults of its ``input_schema`` if any may be missing."""
        if not agent.input_schema or already_filled(value.type, object_of(agent.input_schema)):
            return value.expression
        return call("with_defaults", value.expression, self._form(agent, name))

    def _form(self, agent: AgentBody, name: str) -> Code:
        form = schemas(agent.input_schema or {})
        return self.material.constant(f"{name}_input", form.check or form.sent)

    def router(
        self, node: PlanNode, spec: RouterNode, scope: Scope, indent: str, *, alone: bool
    ) -> Work:
        """``router``: rules first, then a model, then the default; then the chosen agent."""
        base = indent if alone else indent + INDENT
        agents = self.material.constant(
            f"{node.id}_agents",
            mapping(
                (key, self.material.agent(agent, key, (self.permissions,), chosen=True))
                for key, agent in node.agents.items()
            ),
        )
        lines: list[str] = []
        given = scope.value(spec.input)
        value = given.expression
        untrusted = Code("True") if node.untrusted_input else None
        chosen = self.names.new("chosen", f"{node.id}_choice")
        if node.model is not None and isinstance(value, Group):
            variable = self.names.new(f"{node.id}_input")
            lines.append(assignment(variable, value, base))
            value = Code(variable)
        for index, (rule, expr) in enumerate(zip(spec.rules, node.exprs, strict=True)):
            word = "elif" if index else "if"
            lines += [f"{base}{word} {scope.test(expr)}:"]
            lines += [f"{base}{INDENT}{chosen} = {quoted(rule.agent)}"]
        last = base
        if spec.rules:
            lines.append(f"{base}else:")
            last = base + INDENT
        if node.model is not None:
            choose = call(
                "choose_agent",
                Code(f"models[{quoted(self.material.model(node.model))}]"),
                agents,
                value,
                default=Text(spec.default) if spec.default else None,
                untrusted=untrusted,
            )
            lines.append(lay_out(choose, indent=last, before=f"{chosen} = await "))
        else:
            lines.append(f"{last}{chosen} = {quoted(spec.default or '')}")
        forms = {
            key: self._form(agent, key)
            for key, agent in node.agents.items()
            if agent.input_schema and not already_filled(given.type, object_of(agent.input_schema))
        }
        if forms:  # each agent has its own defaults
            inputs = self.material.constant(f"{node.id}_inputs", mapping(forms.items()))
            value = call("with_defaults", value, Code(f"{inputs.text}.get({chosen})"))
        run = call(
            "run_agent",
            Code("models"),
            Code(f"{agents.text}[{chosen}]"),
            value,
            untrusted=untrusted,
        )
        kind = _shared_type([agent.output_type() for agent in node.agents.values()])
        if alone:
            return Work(run, kind, first=lines)
        name = self.names.new(f"{node.id}_step")
        before = [
            f"{indent}async def {name}() -> Any:",
            *lines,
            lay_out(run, indent=base, before="return await "),
            "",
        ]
        return Work(call(name), kind, before=before)

    def tool(self, node: PlanNode, spec: ToolNode, scope: Scope) -> Work:
        """``tool``: a Python function."""
        config = self.material.runtime.project.config.tools[spec.tool]
        gives = schemas(config.output_schema) if config.output_schema else None
        form = None
        if gives is not None:
            form = self.material.constant(f"{spec.tool}_result", gives.check or gives.sent)
        expression = call(
            "call_tool",
            self.material.tool(spec.tool, (self.permissions,)),
            scope.value(spec.input).expression,
            gives=form,
        )
        return Work(expression, node.output_type)

    def request(self, node: PlanNode, spec: HttpNode, scope: Scope) -> Work:
        """``http``: one request to a fixed address."""
        headers: list[tuple[str, Expression]] = [
            (name, Text(value))
            for name, value in (spec.headers or {}).items()
            if name.lower() not in _FIXED_HEADERS
        ]
        if spec.auth is not None:
            key = self.material.key(spec.auth.secret, spec.url, f"step '{node.id}'")
            if spec.auth.scheme == "bearer":
                headers.append(("Authorization", Code('f"Bearer {' + _single(flat(key)) + '}"')))
            else:
                headers.append((spec.auth.header, key))
        body = scope.value(spec.body).expression if spec.body is not None else None
        expression = call(
            "request",
            Text(spec.method),
            Text(spec.url),
            query=scope.value(spec.query).expression if spec.query is not None else None,
            body=body if spec.method != "GET" else None,
            headers=mapping(headers) if headers else None,
            as_json=Code("False") if spec.response == "text" else None,
            max_bytes=literal(spec.max_bytes) if spec.max_bytes != 1_000_000 else None,
            timeout=literal(spec.timeout_s) if spec.timeout_s else None,
        )
        return Work(expression, node.output_type)

    # ------------------------------------------------------------ steps with steps inside

    def each(self, node: PlanNode, spec: MapNode, scope: Scope, indent: str) -> Work:
        """``map``: one step for every item of a list."""
        body = cast(Plan, node.body)
        over = scope.value(spec.over)
        items = over.type.items if over.type is not None and over.type.kind == "array" else None
        item = self.names.new("item")
        inner = Scope(
            f"{scope.path}{node.id}.",
            body,
            outer=scope,
            single=True,
            inputs=scope.inputs,
            item=Value(Code(item), certain(items)),
            loop=scope.loop,
            notes=self.notes,
        )
        inner.work_out_guards()
        step = body.nodes["node"]
        deeper = indent + INDENT
        before: list[str] = []
        function: Expression
        if isinstance(step.spec, _AT_ONCE):
            inner.steps["node"] = Step(Value(Code("None")), self.names.new(f"{node.id}_result"))
            lines = self.plain(step, inner, deeper)
            result = lay_out(inner.result().expression, indent=deeper, before="return ")
            kind = inner.steps["node"].value.type
        else:
            done = self.work(step, inner, deeper, alone=True)
            kind = done.type
            lines = [*done.before, *done.first]
            waited = Before("await ", done.expression)
            value = mapping([(done.only, waited)]) if done.only else waited
            result = lay_out(value, indent=deeper, before="return ")
            if not lines and done.only is None:
                function = Before(f"lambda {item}: ", done.expression)
                result = ""
        if result:
            name = self.names.new(f"{node.id}_one")
            before = [f"{indent}async def {name}({item}: Any) -> Any:", *lines, result, ""]
            function = Code(name)
        expression = call(
            "for_each",
            over.expression,
            function,
            at_once=literal(spec.concurrency),
            at_most=literal(spec.max_items),
        )
        return Work(expression, FieldSpec(type="array", items=kind or FieldSpec()), before=before)

    def loop(self, node: PlanNode, spec: LoopNode, scope: Scope, indent: str) -> Work:
        """``loop``: its steps again and again, until they are good enough."""
        body = cast(Plan, node.body)
        name = self.names.new(f"{node.id}_rounds")
        number, last = self.names.new("round_number"), self.names.new("last")
        seen = {
            "round": Value(Code(number), _NUMBER),
            "input": scope.value(spec.input),
            "last": Value(Code(last), object_of(dict.fromkeys(body.nodes, FieldSpec()))),
        }
        inner = Scope(
            f"{scope.path}{node.id}.",
            body,
            outer=scope,
            inputs=scope.inputs,
            item=scope.item,
            loop=Value(Code("None"), None, seen),
            notes=self.notes,
        )
        one, two, three = (indent + INDENT * depth for depth in (1, 2, 3))
        until = f", until {one_line(spec.until)}" if spec.until else ""
        rounds = f"{spec.max_rounds} round" + ("s" if spec.max_rounds > 1 else "")
        lines = [
            f"{indent}async def {name}() -> dict[str, Any]:",
            *docstring([f"At most {rounds}{until}."], one),
            lay_out(
                mapping((step_id, Code("None")) for step_id in body.nodes),
                indent=one,
                before=f"{last}: dict[str, Any] = ",
            ),
            f"{one}for {number} in range(1, {spec.max_rounds + 1}):",
            *self.graph(inner, two),
        ]
        inner.guard = None
        condition = inner.test(node.exprs[0]) if node.exprs else None
        reads_last = any(
            root == "loop" and path[:1] == ("last",) for e in node.exprs for root, path in e.refs
        )
        if condition and reads_last:  # it means the round before, so ask before that is replaced
            done = self.names.new("done")
            lines.append(f"{two}{done} = {condition}")
            condition = done
        results = [(step_id, inner.reference(Ref(step_id))) for step_id in body.nodes]
        lines.append(
            assignment(last, mapping((key, value.expression) for key, value in results), two)
        )
        if condition:
            lines += [f"{two}if {condition}:", f"{three}break"]
        lines += [f'{one}return {{"rounds": {number}, **{last}}}', ""]
        types = {key: value.type or FieldSpec() for key, value in results}
        kind = object_of({"rounds": FieldSpec(type="integer"), **types})
        return Work(call(name), kind, before=lines)


_FIXED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "upgrade", "te", "trailer"}
)
"""Headers that say how a request is sent. Texo Flow leaves them to the HTTP client too."""


def _odd(place: str) -> bool:
    """Whether a name in a template means something else to Jinja, or to Python as an argument."""
    words = {"true", "false", "none", "True", "False", "None", "__debug__"}
    return place.partition(".")[0] in words or place != unicodedata.normalize("NFKC", place)


def _single(code: str) -> str:
    """Code with the other quotes, for use inside an f-string (needed before Python 3.12)."""
    return code.replace('"', "'")


def _shared_type(types: list[FieldSpec]) -> FieldSpec:
    """What is sure about the answer when any of several agents may give it."""
    shared: dict[str, FieldSpec] = {}
    for name, first in (types[0].properties or {}).items():
        others = [(kind.properties or {}).get(name) for kind in types]
        same = all(o is not None and certain(o) and o.kind == first.kind for o in others)
        plain = first.kind in {"string", "number", "integer", "boolean"}
        if all(o is not None for o in others):
            shared[name] = FieldSpec(type=first.kind) if same and plain else FieldSpec()
    return object_of(shared)
