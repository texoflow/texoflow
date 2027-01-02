"""Compile a validated flow into a run plan, finding every problem before anything runs.

Checks: unknown nodes, agents, tools and models; references to nodes that do not run first;
unknown output fields; enum values that can never match; type mismatches where types are
declared; cycles; secrets used but not declared; agent tool and limit overrides that would
widen an agent; branch cases that disagree with edges; prompt files missing or outside the
project. Every problem is reported at once, each with a fix.
"""

from __future__ import annotations

import ast
import difflib
import heapq
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ruamel.yaml.comments import CommentedMap

from texoflow.compile.expr import Expr, parse_expr
from texoflow.compile.plan import Plan, PlanNode
from texoflow.errors import CompileError, Diagnostic, ExprError, RunError, Severity, SpecError
from texoflow.mcp.command import PROJECT
from texoflow.mcp.files import places_with_workflows
from texoflow.mcp.launch import is_model_key
from texoflow.mcp.lock import Definition
from texoflow.project import ModelRef, Project
from texoflow.providers._openai_models import TOOL_MODELS, tools_refused
from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.pricing import ending
from texoflow.runtime.schema import problems
from texoflow.runtime.values import MAX_VALUE_BYTES, ensure_json
from texoflow.security.hidden import hidden_in
from texoflow.security.net import check_url
from texoflow.security.permissions import always_blocked, host_allowed, is_provider_key
from texoflow.security.redact import strings_in, written_key
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import Limits, Ref, names_text_file, parse_ref
from texoflow.spec.explain import line_of
from texoflow.spec.fields import (
    TEXT_OUTPUT,
    FieldSpec,
    compatible,
    object_of,
)
from texoflow.spec.flow import FlowSpec
from texoflow.spec.nodes import (
    AgentNode,
    BranchNode,
    Edge,
    HttpNode,
    HumanApprovalNode,
    InputNode,
    LlmNode,
    LoopNode,
    MapNode,
    MergeNode,
    Node,
    OutputNode,
    ParallelNode,
    RouterNode,
    ToolNode,
    TransformNode,
)
from texoflow.spec.yamlio import AGENT_SUFFIX, Document, read_text

MAX_DIAGNOSTICS = 200


class _TooManyProblemsError(Exception):
    """Stops compiling once MAX_DIAGNOSTICS problems are found (bounds the work done)."""


_MAX_SUGGESTION_OPTIONS = 500
DEFAULT_ROUTER_MODEL = "fast"
MCP_OUTPUT = object_of({"text": FieldSpec(type="string"), "data": FieldSpec(type="any")})
"""What a tool step with the tool of an MCP server gives."""
_HTTP_OUTPUT = object_of(
    {
        "status": FieldSpec(type="integer"),
        "headers": FieldSpec(type="object"),
        "body": FieldSpec(type="any"),
    }
)


@dataclass
class CompileResult:
    """The plan (when there are no errors) and every diagnostic found."""

    plan: Plan | None
    diagnostics: list[Diagnostic]
    servers: Mapping[str, str] = field(default_factory=dict)
    """Each MCP server the workflow uses, with the first step that does."""

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]

    @property
    def ok(self) -> bool:
        return self.plan is not None and not self.errors

    def raise_for_errors(self) -> Plan:
        """The plan, or a CompileError listing every error."""
        if self.plan is None or self.errors:
            raise CompileError(self.errors)
        return self.plan


_OUTPUTS = "__outputs__"
"""Stands in for a step where the workflow's own outputs are read."""


def _node_path(loc: tuple[str | int, ...], node: str | None) -> str | None:
    """Where a problem is: ``review.writer`` for a step inside the loop ``review``.

    The step a ``map`` repeats is called ``node``, as in the file.
    """
    if node is None or node == _OUTPUTS:
        return None
    path: list[str] = []
    parts = list(loc)
    while parts:
        key = parts.pop(0)
        if key == "nodes" and parts:
            path.append(str(parts.pop(0)))
        elif key == "node" and path:
            path.append("node")
        else:
            break
    return ".".join(path) if path else node


@dataclass
class _Scope:
    """What references may see while checking one graph (the flow, a loop body, a map step)."""

    loc: tuple[str | int, ...]
    ids: list[str]
    preds: dict[str, dict[str, None]] = field(default_factory=dict)
    """The steps before each step, in edge order (a dict without values: an ordered set)."""
    succs: dict[str, list[str]] = field(default_factory=dict)
    ancestors: dict[str, set[str]] = field(default_factory=dict)
    types: dict[str, FieldSpec | None] = field(default_factory=dict)
    outer_types: dict[str, FieldSpec | None] = field(default_factory=dict)
    """Nodes of enclosing graphs that run before this one."""
    outer_all: set[str] = field(default_factory=set)
    item: FieldSpec | bool | None = False
    """False outside a map; otherwise the item type (None if unknown)."""
    loop_input: FieldSpec | bool | None = False
    """False outside a loop; otherwise the loop input type (None if unknown)."""
    loop_types: dict[str, FieldSpec | None] = field(default_factory=dict)

    def seen_inside(self, name: str) -> dict[str, FieldSpec | None]:
        """Steps the body of ``name`` may read: those before it, here and further out.

        A step beside it hides one further out with the same id: which of the two the body got
        would depend on which had finished.
        """
        further = {k: v for k, v in self.outer_types.items() if k == name or k not in self.ids}
        return {**further, **{a: self.types.get(a) for a in self.ancestors.get(name, set())}}


def _suggest(word: str, options: Iterable[str]) -> str:
    choices = list(options)
    if len(choices) > _MAX_SUGGESTION_OPTIONS:
        return ""
    match = difflib.get_close_matches(word, choices, n=1, cutoff=0.6)
    return f" Did you mean '{match[0]}'?" if match else ""


def _fields_of(spec: FieldSpec | None) -> list[str]:
    if spec is None or spec.properties is None:
        return []
    return list(spec.properties)


class _Compiler:
    """Checks one workflow and builds its plan. It collects problems and goes on where it can."""

    def __init__(self, flow: FlowSpec, project: Project, file: Path | None, tree: Any) -> None:
        self.flow = flow
        self.project = project
        self.file = file
        self.tree = tree
        self.diagnostics: list[Diagnostic] = []
        self.used_secrets: dict[str, str] = {}
        self.checked_agents: set[str] = set()
        self.undescribed_tools: set[str] = set()
        self.servers: dict[str, str] = {}
        self.skills_checked: set[str] = set()
        self.definitions: dict[str, Definition | None] = {}
        self.ending_models: set[str] = set()
        self.read_prompts: set[str] = set()
        agents, broken = project.readable_agents()
        self.library: dict[str, AgentSpec] = {k: d.model for k, d in agents.items()}
        self.diagnostics.extend(broken)
        files = {d.file.name for d in broken if d.file is not None}
        self.broken_agents = {name.removesuffix(AGENT_SUFFIX) for name in files}

    # ------------------------------------------------------------ reporting

    def report(  # noqa: PLR0917 - (code, message, fix, loc, node) reads well at every call
        self,
        code: str,
        message: str,
        fix: str,
        loc: tuple[str | int, ...] = (),
        node: str | None = None,
        severity: Severity = "error",
    ) -> None:
        """Note a problem, with its line in the file. After too many, the check ends."""
        if len(self.diagnostics) >= MAX_DIAGNOSTICS:
            self.diagnostics.append(
                Diagnostic(
                    f"Stopped after {MAX_DIAGNOSTICS} problems.",
                    "Fix these first, then check again.",
                    code="too_many",
                    file=self.file,
                )
            )
            raise _TooManyProblemsError
        line = line_of(self.tree, loc) if self.tree is not None and loc else None
        self.diagnostics.append(
            Diagnostic(
                message=message,
                fix=fix,
                severity=severity,
                code=code,
                file=self.file,
                line=line,
                node=_node_path(loc, node),
            )
        )

    # ---------------------------------------------------------------- graph

    def graph(
        self, scope: _Scope, edges: list[Edge], nodes: Mapping[str, Node]
    ) -> tuple[str, ...] | None:
        """Read the edges: who follows whom, and an order to run in. None if they form a circle."""
        succs: dict[str, list[str]] = {n: [] for n in scope.ids}
        scope.succs = succs
        scope.preds = {n: {} for n in scope.ids}
        for index, (src, dst) in enumerate(edges):
            bad = [n for n in (src, dst) if n not in nodes]
            for name in bad:
                self.report(
                    "unknown_node",
                    f"Edge [{src}, {dst}] uses unknown node '{name}'.",
                    ("Add the node or fix the edge." + _suggest(name, scope.ids)).strip(),
                    (*scope.loc[:-1], "edges", index),
                )
            if bad:
                continue
            if src not in scope.preds[dst]:  # set lookup: duplicate edges are ignored
                succs[src].append(dst)
                scope.preds[dst][src] = None
        position = {n: i for i, n in enumerate(scope.ids)}
        indegree = {n: len(scope.preds[n]) for n in scope.ids}
        # Kahn's algorithm with a heap: ties keep the order nodes appear in the file.
        ready = [(position[n], n) for n in scope.ids if indegree[n] == 0]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            _, current = heapq.heappop(ready)
            order.append(current)
            for nxt in succs[current]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    heapq.heappush(ready, (position[nxt], nxt))
        if len(order) != len(scope.ids):
            cycle = self._find_cycle(scope.preds, {n for n in scope.ids if n not in order})
            first = min(range(len(cycle) - 1), key=lambda i: position[cycle[i]])
            cycle = [*cycle[first:-1], *cycle[:first], cycle[first]]
            self.report(
                "cycle",
                f"These steps would run in a circle: {' → '.join(cycle)}.",
                "A step can only follow steps that finish before it. To repeat steps, put them "
                "in a loop step with max_rounds.",
                (*scope.loc[:-1], "edges"),
            )
            return None
        for name in order:
            seen: set[str] = set()
            for pred in scope.preds[name]:
                seen.add(pred)
                seen |= scope.ancestors[pred]
            scope.ancestors[name] = seen
        self._warn_isolated(scope)
        return tuple(order)

    def _warn_isolated(self, scope: _Scope) -> None:
        """Warn about steps that no edge touches, when there are others."""
        if len(scope.ids) < 2:
            return
        for name in scope.ids:
            if not scope.preds[name] and not scope.succs[name]:
                self.report(
                    "isolated",
                    f"Node '{name}' is not connected to any other node.",
                    "Connect it with an edge, or remove it.",
                    (*scope.loc, name),
                    name,
                    "warning",
                )

    @staticmethod
    def _find_cycle(preds: Mapping[str, Iterable[str]], stuck: set[str]) -> list[str]:
        """Every node left after topological sorting has a stuck predecessor: walk back."""
        current = min(stuck)
        path = [current]
        while True:
            current = min(p for p in preds[current] if p in stuck)
            if current in path:
                cycle = path[path.index(current) :]
                cycle.reverse()
                return [*cycle, cycle[0]]
            path.append(current)

    # ----------------------------------------------------------- references

    def check_ref(self, ref: Ref, node: str, scope: _Scope, where: str) -> FieldSpec | None:
        """Check one reference used by ``node``; return its type (None if unknown or invalid)."""
        found = self._ref_base(ref, node, scope, where)
        if found is None:
            return None
        base, path = found
        if base is None:
            return None
        try:
            return base.lookup(path)
        except KeyError as missing:
            self._unknown_field(ref, base, path, str(missing.args[0]), (node, scope, where))
            return None

    _Resolved = tuple[FieldSpec | None, tuple[str, ...]] | None
    """(base type, remaining field path), or None when an error was reported."""

    def _ref_base(self, ref: Ref, node: str, scope: _Scope, where: str) -> _Resolved:
        """The type that a reference starts from, and the path left to follow in it."""
        loc = (*scope.loc, node)
        if ref.root == "inputs":
            return self._input_base(ref, node, loc, where)
        if ref.root == "item":
            if scope.item is False:
                self.report(
                    "item_outside_map",
                    f"{where} uses {ref} outside a map node.",
                    "$item is only available inside a map node's step.",
                    loc,
                    node,
                )
                return None
            return (None if scope.item is True else scope.item), ref.path
        if ref.root == "loop":
            return self._loop_base(ref, node, scope, where)
        return self._node_base(ref, node, scope, where)

    def _input_base(self, ref: Ref, node: str, loc: tuple[str | int, ...], where: str) -> _Resolved:
        """``$inputs`` or ``$inputs.<name>``."""
        if not ref.path:
            return object_of(dict(self.flow.inputs)), ()
        name = ref.path[0]
        if name not in self.flow.inputs:
            self.report(
                "unknown_input",
                f"{where} uses {ref}, but the flow has no input '{name}'.",
                (
                    "Declare it under inputs:, or fix the name." + _suggest(name, self.flow.inputs)
                ).strip(),
                loc,
                node,
            )
            return None
        return self.flow.inputs[name], ref.path[1:]

    def _loop_base(self, ref: Ref, node: str, scope: _Scope, where: str) -> _Resolved:
        """``$loop.round``, ``$loop.input`` or ``$loop.last.<step>``, inside a loop only."""
        loc = (*scope.loc, node)
        if scope.loop_input is False:
            self.report(
                "loop_outside_loop",
                f"{where} uses {ref} outside a loop.",
                "$loop.round, $loop.input and $loop.last are only available inside a loop node.",
                loc,
                node,
            )
            return None
        head, rest = (ref.path[0], ref.path[1:]) if ref.path else ("", ())
        if head == "round":
            return FieldSpec(type="integer"), rest
        if head == "input":
            return (None if scope.loop_input is True else scope.loop_input), rest
        if head == "last" and rest and rest[0] in scope.loop_types:
            return scope.loop_types[rest[0]], rest[1:]
        self.report(
            "unknown_ref",
            f"{where} uses {ref}.",
            "Use $loop.round, $loop.input.<field> or $loop.last.<node in this loop>.<field>.",
            loc,
            node,
        )
        return None

    def _node_base(self, ref: Ref, node: str, scope: _Scope, where: str) -> _Resolved:
        """``$<step>``: a step that runs before this one, here or around this loop or map."""
        loc = (*scope.loc, node)
        root = ref.root
        if root in scope.ids:
            if root in scope.ancestors.get(node, set()):
                return scope.types.get(root), ref.path
            self.report(
                "not_before",
                f"{where} uses {ref}, but '{root}' does not run before '{node}'.",
                f"Add the edge [{root}, {node}] (or a path of edges).",
                loc,
                node,
            )
            return None
        if root in scope.outer_types:
            return scope.outer_types[root], ref.path
        if root in scope.outer_all:
            self.report(
                "not_before",
                f"{where} uses {ref}, but '{root}' does not run before this step.",
                f"Add an edge from '{root}' to the node containing this step.",
                loc,
                node,
            )
            return None
        known = [*scope.ids, *scope.outer_types, "inputs"]
        self.report(
            "unknown_ref",
            f"{where} uses {ref}, but there is no node '{root}'.",
            ("Fix the reference." + _suggest(root, known)).strip(),
            loc,
            node,
        )
        return None

    def _unknown_field(
        self,
        ref: Ref,
        base: FieldSpec,
        path: tuple[str, ...],
        name: str,
        context: tuple[str, _Scope, str],
    ) -> None:
        """Report a field that is not there, with the ones that are."""
        node, scope, where = context
        prefix = path[: path.index(name)] if name in path else ()
        try:
            parent = base.lookup(prefix)
        except KeyError:  # pragma: no cover - the prefix resolved before the failing part
            parent = None
        fields = _fields_of(parent)
        listing = f" Its fields: {', '.join(fields)}." if fields else ""
        self.report(
            "unknown_field",
            f"{where} uses {ref}, but there is no field '{name}'.{listing}",
            ("Fix the field name." + _suggest(name, fields)).strip(),
            (*scope.loc, node),
            node,
        )

    def value_type(  # noqa: PLR0911 - one return per kind of value
        self, value: Any, node: str, scope: _Scope, where: str
    ) -> FieldSpec | None:
        """Check every reference in an input value and infer its type."""
        if isinstance(value, str):
            try:
                ref = parse_ref(value)
            except ValueError as exc:  # pragma: no cover - caught by spec validation
                self.report("bad_ref", str(exc), "Fix the reference.", (*scope.loc, node), node)
                return None
            if ref is not None:
                return self.check_ref(ref, node, scope, where)
            return FieldSpec(type="string")
        if isinstance(value, Mapping):
            return object_of(
                {k: self.value_type(v, node, scope, where) or FieldSpec() for k, v in value.items()}
            )
        if isinstance(value, list):
            for item in value:
                self.value_type(item, node, scope, where)
            return FieldSpec(type="array")
        if value is None:
            return None
        if isinstance(value, bool):
            return FieldSpec(type="boolean")
        return FieldSpec(type="integer" if isinstance(value, int) else "number")

    def expression(self, source: str, node: str, scope: _Scope, where: str) -> Expr | None:
        """Read a condition and check what it refers to. None if it cannot be read."""
        try:
            expr = parse_expr(source)
        except ExprError as exc:
            self.report(
                "bad_expression", f"{where}: {exc.message}", exc.fix, (*scope.loc, node), node
            )
            return None
        types: dict[str, FieldSpec | None] = {}
        for root, path in expr.refs:
            key = "$" + ".".join((root, *path))
            types[key] = self.check_ref(Ref(root, path), node, scope, where)
        self._check_enum_literals(expr, types, node, scope, where)
        return expr

    def _check_enum_literals(
        self,
        expr: Expr,
        types: dict[str, FieldSpec | None],
        node: str,
        scope: _Scope,
        where: str,
    ) -> None:
        """Flag comparisons with a value the field can never have (``== "refund"``)."""
        for item in ast.walk(expr.tree):
            if not isinstance(item, ast.Compare) or len(item.ops) != 1:
                continue
            left, right = item.left, item.comparators[0]
            pairs = [(left, right), (right, left)]
            if isinstance(item.ops[0], ast.In | ast.NotIn):
                # Only a list holds whole values: "bill" in $a.kind looks for a part of the text.
                pairs = [(left, right)] if isinstance(right, ast.List | ast.Tuple) else []
            for ref_side, lit_side in pairs:
                spec = types.get(_ref_key(ref_side))
                if spec is None or spec.enum is None:
                    continue
                literals = _literals(lit_side)
                bad = [v for v in literals if v not in spec.enum]
                for value in bad:
                    options = ", ".join(str(v) for v in spec.enum)
                    self.report(
                        "enum_value",
                        f"{where} compares with {value!r}, which is not one of: {options}.",
                        (
                            "Use one of the listed values."
                            + _suggest(str(value), [str(v) for v in spec.enum])
                        ).strip(),
                        (*scope.loc, node),
                        node,
                    )

    # --------------------------------------------------------------- models

    def model(self, name: str, node: str, scope: _Scope, field_name: str) -> ModelRef | None:
        """The provider and model behind a name, or None after reporting what is missing."""
        ref = self.project.resolve_model(name)
        loc = (*scope.loc, node, field_name)
        if ref is None:
            target = self.project.config.models.get(name)
            if target is not None and ":" in target:
                provider = target.split(":", 1)[0]
                self.report(
                    "unknown_provider",
                    f"Model '{name}' points to provider '{provider}', which is not configured.",
                    f"Add [providers.{provider}] to texo.toml.",
                    loc,
                    node,
                )
            else:
                aliases = list(self.project.config.models)
                self.report(
                    "unknown_model",
                    f"Model '{name}' is not defined.",
                    f'Add it under [models] in texo.toml, e.g. {name} = "ollama:llama3.2".'
                    + _suggest(name, aliases),
                    loc,
                    node,
                )
            return None
        secret = self.project.config.providers[ref.provider].secret
        if secret is not None:
            self.used_secrets.setdefault(secret, f"model '{name}' (provider '{ref.provider}')")
        self._check_ending(ref, loc, node)
        return ref

    def _check_ending(self, ref: ModelRef, loc: tuple[str | int, ...], node: str) -> None:
        """Warn, once for each model, about one that its vendor shuts down."""
        config = self.project.config.providers[ref.provider]
        home = DEFAULT_URLS.get(config.kind)
        own = not config.base_url or config.base_url.rstrip("/") == (home or "").rstrip("/")
        end = ending(config.kind, ref.model) if own else None
        if end is None or ref.model in self.ending_models:
            return
        self.ending_models.add(ref.model)
        self.report(
            "model_ending",
            f"The vendor of {ref.model} shuts it down on {end.day.isoformat()}. From then on, "
            "every call to it fails.",
            f"Change it to {end.successor}"
            + (f" under [models] in texo.toml (alias '{ref.alias}')." if ref.alias else "."),
            loc,
            node,
            severity="warning",
        )

    def check_prompt(self, spec: LlmNode, node: str, scope: _Scope) -> None:
        """The prompt of an llm step: its file, and the names in ``{{ }}`` it will be given."""
        self.text_or_file(spec.prompt, node, scope, "prompt")
        text = spec.prompt
        if names_text_file(text):
            path = self.project.resolve_path(text.strip())
            if path is None or not path.is_file() or always_blocked(self.project, path):
                return  # reported above
            try:
                text = read_text(path)
            except SpecError:
                return
        if "{{" in text or "{%" in text:  # otherwise it is sent as it is
            self._check_template(text, node, scope, "prompt", spec.input)

    def text_or_file(self, text: str | None, node: str, scope: _Scope, field_name: str) -> None:
        """Check a setting that holds a text or names a file: the file must be there and allowed."""
        if text is None or not names_text_file(text):
            return
        loc = (*scope.loc, node, field_name)
        path = self.project.resolve_path(text.strip())
        if path is None:
            self.report(
                "path_outside",
                f"{field_name} file '{text}' is outside the project folder.",
                "Keep prompt files inside the project, e.g. prompts/name.md.",
                loc,
                node,
            )
        elif always_blocked(self.project, path):
            self.report(
                "path_blocked",
                f"{field_name} file '{text}' may not be used as a prompt (secrets and run "
                "history).",
                "Keep prompts in prompts/.",
                loc,
                node,
            )
        elif not path.is_file():
            self.report(
                "file_missing",
                f"{field_name} file '{text}' does not exist.",
                f"Create {text}, or write the text inline.",
                loc,
                node,
            )
        elif text not in self.read_prompts:
            self.read_prompts.add(text)
            try:
                self.check_hidden(read_text(path), f"{field_name} file '{text.strip()}'", loc, node)
            except SpecError as exc:  # not text, or too large: it could not be used either
                self.diagnostics.extend(exc.diagnostics)

    def check_hidden(
        self, value: Any, where: str, loc: tuple[str | int, ...], node: str | None = None
    ) -> None:
        """Refuse keys written into a file; warn about characters only a model would see."""
        key = written_key(value)
        if key is not None:
            self.report(
                "key_in_file",
                f"{where[0].upper()}{where[1:]} holds what looks like {key}.",
                "Take it out and replace it at its provider. Store the new one with: texo secrets "
                "set <name>, and name it under auth: or in texo.toml.",
                loc,
                node,
            )
        codes = hidden_in("\n".join(strings_in(value)))
        if codes:
            listed = ", ".join(codes[:5]) + (f" and {len(codes) - 5} more" if codes[5:] else "")
            self.report(
                "hidden_characters",
                f"The {where} holds characters that do not show on screen ({listed}).",
                "Remove them. Hidden text can give a model instructions that nobody reading the "
                "file sees.",
                loc,
                node,
                severity="warning",
            )

    # --------------------------------------------------------------- agents

    def check_library_agent(self, agent_id: str, node: str, scope: _Scope) -> AgentSpec | None:
        """The agent with this id. Its own file is checked the first time it is used."""
        agent = self.library.get(agent_id)
        if agent is None and agent_id in self.broken_agents:
            return None  # what is wrong with its file is said already
        if agent is None:
            self.report(
                "unknown_agent",
                f"There is no agent '{agent_id}' in agents/.",
                (
                    f"Create agents/{agent_id}.agent.yaml, or fix the id."
                    + _suggest(agent_id, self.library)
                ),
                (*scope.loc, node),
                node,
            )
            return None
        if agent_id not in self.checked_agents:
            self.checked_agents.add(agent_id)
            self.check_agent_body(agent, node, scope, f"agent '{agent_id}'")
            self.check_hidden(agent.model_dump(), f"agent '{agent_id}'", (*scope.loc, node), node)
            self._check_delegate_cycle(agent_id, node, scope)
        return agent

    def check_agent_body(self, agent: AgentBody, node: str, scope: _Scope, label: str) -> None:
        """Check what an agent names: its model, instructions, tools and delegates."""
        ref = self.model(agent.model, node, scope, "agent")
        if ref is not None and (agent.tools or agent.delegates or agent.skills):
            has = "tools or delegates" if agent.tools or agent.delegates else "skills"
            self.check_takes_tools(ref, node, scope, f"{label} has {has}")
        self.text_or_file(agent.instructions, node, scope, "instructions")
        for tool in agent.tools:
            if tool not in self.project.config.tools:
                self.report(
                    "unknown_tool",
                    f"{label} lists tool '{tool}', which is not registered.",
                    f'Add [tools.{tool}] to texo.toml with function = "module:function".'
                    + _suggest(tool, self.project.config.tools),
                    (*scope.loc, node),
                    node,
                )
            elif self.project.config.tools[tool].server is not None:
                self.server_tool(tool, node, scope)
                self.check_agent_reaches(agent, tool, node, scope, label)
            else:
                self.check_tool_described(tool, node, scope, label)
        for skill in agent.skills:
            self.check_skill(skill, node, scope)
        for delegate in agent.delegates:
            if delegate in self.broken_agents and delegate not in self.library:
                continue
            if delegate not in self.library:
                self.report(
                    "unknown_agent",
                    f"{label} delegates to unknown agent '{delegate}'.",
                    (
                        "Create it in agents/ or remove it from delegates."
                        + _suggest(delegate, self.library)
                    ),
                    (*scope.loc, node),
                    node,
                )
            else:
                self.check_library_agent(delegate, node, scope)

    def check_skill(self, name: str, node: str, scope: _Scope) -> None:
        """Read a skill as a run would, once, and say what of it is not used."""
        if name in self.skills_checked:
            return
        self.skills_checked.add(name)
        loc = (*scope.loc, node)
        try:
            skill = self.project.skill(name)
        except SpecError as error:
            where = _node_path(loc, node)
            self.diagnostics.extend(replace(d, node=where) for d in error.diagnostics)
            return
        for file, what in skill.easily_missed():
            self.report(
                "skill_easily_missed",
                f"{file} in the skill '{name}' has {what}. A model reads it all the same.",
                "Open the file in a text editor and read all of it.",
                loc,
                node,
                "warning",
            )
        if left_out := skill.left_out:
            more = f" and {len(left_out) - 3} more" if left_out[3:] else ""
            self.report(
                "skill_left_out",
                f"The skill '{name}' brings {', '.join(left_out[:3])}{more}, which Texo Flow does "
                "not use: an agent only reads the instructions, and nothing in a skill is run.",
                "Check that the instructions make sense without it, and delete what is not needed.",
                loc,
                node,
                "warning",
            )

    def server_tool(self, tool: str, node: str, scope: _Scope) -> Definition | None:
        """What ``mcp.lock`` says about a tool of an MCP server. Each problem is reported once."""
        if tool in self.definitions:
            return self.definitions[tool]
        config = self.project.config.tools[tool]
        server, loc = config.server or "", (*scope.loc, node)
        found = None
        try:
            found = self.project.definition(tool)
        except SpecError as error:
            self.report("mcp_lock", error.message, error.fix, loc, node)
        else:
            if found is None:
                self.report(
                    "mcp_lock",
                    f"mcp.lock does not say what the tool '{config.server_tool}' of the MCP server "
                    f"'{server}' is.",
                    f"Look at it and decide with: texo mcp trust {server}",
                    loc,
                    node,
                )
        self.definitions[tool] = found
        if server not in self.servers:
            self.servers[server] = _node_path(loc, node) or node
            self._check_server(server, node, loc)
        return found

    def _check_server(self, server: str, node: str, loc: tuple[str | int, ...]) -> None:
        """What a server is given must be allowed, and should not be more than it needs."""
        config = self.project.config.mcp[server]
        for secret in config.secrets:
            self.used_secrets.setdefault(secret, f"the MCP server '{server}'")
            if is_model_key(self.project, secret):
                self.report(
                    "model_key",
                    f"The MCP server '{server}' would get '{secret}', a model provider's key.",
                    "Model keys are only sent to their model provider. Store a separate key for "
                    "the server with: texo secrets set <name>",
                    loc,
                    node,
                )
        host = config.host
        if host is not None and not host_allowed(host, self.flow.permissions.network):
            self.report(
                "host_not_allowed",
                f"The MCP server '{server}' will be refused: {host} is not in permissions.network.",
                f"If this is intended, add to this flow: permissions: {{network: [{host}]}}",
                loc,
                node,
                "warning",
            )
        for place in places_with_workflows(self.project, server)[:1]:
            self.report(
                "mcp_whole_project",
                f"The MCP server '{server}' gets {place}, where it could change what your "
                "workflows do.",
                f"Give it a folder of its own under [mcp.{server}] in texo.toml, like "
                f"{PROJECT}/notes.",
                loc,
                node,
                "warning",
            )

    def check_agent_reaches(
        self, agent: AgentBody, tool: str, node: str, scope: _Scope, label: str
    ) -> None:
        """An agent's own permissions count too; without them every call would be refused."""
        server = self.project.config.tools[tool].server or ""
        config, own = self.project.config.mcp[server], agent.permissions
        missing = [f"secrets: [{name}]" for name in config.secrets if name not in own.secrets]
        if config.host is not None and not host_allowed(config.host, own.network):
            missing.append(f"network: [{config.host}]")
        if missing:
            self.report(
                "agent_permissions",
                f"{label} may not use tool '{tool}': its own permissions leave out what the MCP "
                f"server '{server}' needs.",
                f"Add to the agent: permissions: {{{', '.join(missing)}}}",
                (*scope.loc, node),
                node,
                "warning",
            )

    def check_tool_described(self, tool: str, node: str, scope: _Scope, label: str) -> None:
        """Warn, once for each tool, when the model is not told which arguments the tool takes."""
        if self.project.config.tools[tool].input_schema is not None or (
            tool in self.undescribed_tools
        ):
            return
        self.undescribed_tools.add(tool)
        self.report(
            "tool_without_input",
            f"{label} uses tool '{tool}', but the model is not told which arguments it takes.",
            f"Add them to [tools.{tool}] in texo.toml, such as "
            'input_schema = { query = { type = "string" } }. If it takes none: input_schema = {}',
            (*scope.loc, node),
            node,
            severity="warning",
        )

    def check_takes_tools(self, ref: ModelRef, node: str, scope: _Scope, needs: str) -> None:
        """Warn about an OpenAI model whose first call would be refused, after earlier steps ran."""
        config = self.project.config.providers[ref.provider]
        if config.api == "chat_completions" and tools_refused(ref.model):
            self.report(
                "model_without_tools",
                f"{needs}, but OpenAI's {ref.model} takes no tools "
                f"through Chat Completions, which provider '{ref.provider}' is set to use.",
                f'Remove api = "chat_completions" from [providers.{ref.provider}] in texo.toml, '
                f"or use {TOOL_MODELS}.",
                (*scope.loc, node),
                node,
                severity="warning",
            )

    def _check_delegate_cycle(self, start: str, node: str, scope: _Scope) -> None:
        """Report agents that would hand a request on in a circle, back to ``start``."""
        # Each agent is looked at once: walking every path would not end with many delegates.
        asked_by: dict[str, str] = {}
        waiting = deque([start])
        while waiting:
            current = waiting.popleft()
            agent = self.library.get(current)
            for nxt in agent.delegates if agent else []:
                if nxt == start:
                    path = [start]
                    while current != start:
                        path.append(current)
                        current = asked_by[current]
                    self.report(
                        "delegate_cycle",
                        f"Agents delegate in a circle: {' → '.join([start, *reversed(path)])}.",
                        "Remove one of the delegates.",
                        (*scope.loc, node),
                        node,
                    )
                    return
                if nxt not in asked_by:
                    asked_by[nxt] = current
                    waiting.append(nxt)

    def agent_node(self, name: str, spec: AgentNode, scope: _Scope, pn: PlanNode) -> None:
        """The agent as this step uses it, with the step's own task, tools and limits."""
        if isinstance(spec.agent, str):
            base: AgentBody | None = self.check_library_agent(spec.agent, name, scope)
            label = f"agent '{spec.agent}'"
        else:
            base = spec.agent
            label = "inline agent"
            self.check_agent_body(base, name, scope, label)
        self.value_type(spec.input, name, scope, f"node '{name}' input")
        if base is None:
            return
        data = base.model_dump(exclude={"version", "id"})
        if spec.task is not None:
            data["task"] = spec.task
        if spec.tools is not None:
            extra = [t for t in spec.tools if t not in base.tools]
            for tool in extra:
                self.report(
                    "tool_not_allowed",
                    f"Node '{name}' gives {label} tool '{tool}', which the agent does not allow.",
                    f"Add '{tool}' to the agent's tools, or remove it from this node.",
                    (*scope.loc, name, "tools"),
                    name,
                )
            data["tools"] = [t for t in spec.tools if t in base.tools]
            self._check_delegated_tools(base, set(data["tools"]), name, scope, label)
        if spec.limits is not None:
            data["limits"] = self._tighter_limits(
                base.limits, spec.limits, name, scope
            ).model_dump()
        if base.input_schema is not None and isinstance(spec.input, Mapping):
            self._check_inputs(base.input_schema, spec.input, name, scope, label)
        pn.agent = AgentBody.model_validate(data)
        pn.model = self.project.resolve_model(pn.agent.model)
        pn.output_type = pn.agent.output_type()

    def _check_delegated_tools(
        self, base: AgentBody, allowed: set[str], name: str, scope: _Scope, label: str
    ) -> None:
        """A node that narrows an agent's tools must not leave them reachable via delegates."""
        reachable: dict[str, str] = {}
        stack, seen = list(base.delegates), set()
        while stack:
            agent_id = stack.pop()
            agent = self.library.get(agent_id)
            if agent is None or agent_id in seen:
                continue
            seen.add(agent_id)
            for tool in agent.tools:
                reachable.setdefault(tool, agent_id)
            stack.extend(agent.delegates)
        for tool, via in sorted(reachable.items()):
            if tool not in allowed:
                self.report(
                    "tool_via_delegate",
                    f"Node '{name}' removes tool '{tool}' from {label}, but its delegate "
                    f"'{via}' can still use it.",
                    f"Allow '{tool}' on this node, or use an agent without that delegate.",
                    (*scope.loc, name, "tools"),
                    name,
                )

    def _tighter_limits(self, base: Limits, override: Limits, name: str, scope: _Scope) -> Limits:
        """The agent's limits with those of the step, which may only be lower."""
        merged = base.model_dump()
        for key, value in override.model_dump(exclude_none=True).items():
            current = merged.get(key)
            if current is not None and value > current:
                self.report(
                    "looser_limit",
                    f"Node '{name}' sets limits.{key} to {value}, looser "
                    f"than the agent's {current}.",
                    "A node may only tighten an agent's "
                    "limits; lower the value or change the agent.",
                    (*scope.loc, name, "limits"),
                    name,
                )
                continue
            merged[key] = value
        return Limits.model_validate(merged)

    def _check_inputs(
        self,
        schema: Mapping[str, FieldSpec],
        given: Mapping[str, Any],
        name: str,
        scope: _Scope,
        label: str,
    ) -> None:
        """Check what a step passes against the fields that a tool or agent takes."""
        for key, spec in schema.items():
            if key not in given:
                if spec.required and spec.default is None:
                    self.report(
                        "missing_input",
                        f"Node '{name}' does not pass '{key}', which {label} requires.",
                        f"Add '{key}:' to the node's input.",
                        (*scope.loc, name, "input"),
                        name,
                    )
                elif spec.default is not None and problems(spec.default, spec):
                    self.report(
                        "bad_default",
                        f"Node '{name}' does not pass '{key}', and the default {label} has for it "
                        f"does not match its type {spec.kind}.",
                        "Change that default or its type, or pass a value.",
                        (*scope.loc, name, "input"),
                        name,
                    )
                continue
            produced = self.value_type(given[key], name, scope, f"node '{name}' input")
            if not compatible(produced, spec):
                have = produced.kind if produced else "any"
                self.report(
                    "type_mismatch",
                    f"Node '{name}' passes {have} as '{key}', but {label} expects {spec.kind}.",
                    "Pass a value of the expected type.",
                    (*scope.loc, name, "input"),
                    name,
                )

    # ---------------------------------------------------------------- nodes

    def node(self, name: str, spec: Node, scope: _Scope) -> PlanNode:
        """Check one node and resolve what the runtime needs for it."""
        pn = PlanNode(id=name, spec=spec, preds=tuple(scope.preds.get(name, ())))
        _HANDLERS[type(spec)](self, name, spec, scope, pn)
        fallback = getattr(spec, "fallback_model", None)
        if isinstance(fallback, str):
            pn.fallback = self.model(fallback, name, scope, "fallback_model")
        return pn

    def llm_node(self, name: str, spec: LlmNode, scope: _Scope, pn: PlanNode) -> None:
        pn.model = self.model(spec.model, name, scope, "model")
        self.check_prompt(spec, name, scope)
        self.text_or_file(spec.system, name, scope, "system")
        self.value_type(spec.input, name, scope, f"node '{name}' input")
        pn.output_type = (
            object_of(spec.output_schema) if spec.output_schema is not None else TEXT_OUTPUT
        )

    def tool_node(self, name: str, spec: ToolNode, scope: _Scope, pn: PlanNode) -> None:
        """The tool must be registered and take what it is given."""
        self.value_type(spec.input, name, scope, f"node '{name}' input")
        tool = self.project.config.tools.get(spec.tool)
        if tool is None:
            self.report(
                "unknown_tool",
                f"Tool '{spec.tool}' is not registered.",
                f"Add [tools.{spec.tool}] to texo.toml."
                + _suggest(spec.tool, self.project.config.tools),
                (*scope.loc, name),
                name,
            )
            return
        given = {} if spec.input is None else spec.input
        if tool.server is not None:
            self._server_tool_node(name, spec, given, scope)
            pn.output_type = MCP_OUTPUT
            return
        if tool.input_schema is not None and isinstance(given, Mapping):
            self._check_inputs(tool.input_schema, given, name, scope, f"tool '{spec.tool}'")
            for key in given:
                if key not in tool.input_schema:
                    self.report(
                        "unknown_input",
                        f"Node '{name}' passes '{key}', which tool '{spec.tool}' does not take.",
                        "Remove it, fix its name, or add it to the tool's input_schema."
                        + _suggest(str(key), tool.input_schema),
                        (*scope.loc, name, "input"),
                        name,
                    )
        pn.output_type = object_of(tool.output_schema) if tool.output_schema else None

    def _server_tool_node(self, name: str, spec: ToolNode, given: Any, scope: _Scope) -> None:
        """The names that the server's tool takes; the server checks the values."""
        definition = self.server_tool(spec.tool, name, scope)
        if definition is None or not isinstance(given, Mapping):
            return
        loc = (*scope.loc, name, "input")
        for key in definition.required:
            if key not in given:
                self.report(
                    "missing_input",
                    f"Node '{name}' does not pass '{key}', which tool '{spec.tool}' requires.",
                    f"Add '{key}:' to the node's input.",
                    loc,
                    name,
                )
        known = definition.names
        for key in given:
            if known is not None and key not in known:
                self.report(
                    "unknown_input",
                    f"Node '{name}' passes '{key}', which tool '{spec.tool}' does not take.",
                    "Remove it, or fix its name." + _suggest(str(key), known),
                    loc,
                    name,
                )

    def http_node(self, name: str, spec: HttpNode, scope: _Scope, pn: PlanNode) -> None:
        self.http(name, spec, scope)
        pn.output_type = _HTTP_OUTPUT

    def branch_node(self, name: str, spec: BranchNode, scope: _Scope, pn: PlanNode) -> None:
        exprs = [
            self.expression(c.when, name, scope, f"node '{name}' case {i + 1}")
            for i, c in enumerate(spec.cases)
        ]
        pn.exprs = tuple(e for e in exprs if e is not None)
        self.branch_edges(name, spec, scope)
        pn.output_type = object_of({"goto": FieldSpec(type="string")})

    def transform_node(self, name: str, spec: TransformNode, scope: _Scope, pn: PlanNode) -> None:
        self.value_type(spec.input, name, scope, f"node '{name}' input")
        if spec.template is not None:
            self._check_template(spec.template, name, scope, "template", spec.input)
            pn.output_type = TEXT_OUTPUT
        else:
            pn.output_type = self.value_type(spec.set, name, scope, f"node '{name}' set")

    def approval_node(
        self, name: str, spec: HumanApprovalNode, scope: _Scope, pn: PlanNode
    ) -> None:
        """An approval gives the value on with the answer. It cannot stand in a loop or a map."""
        if scope.loop_input is not False or scope.item is not False:
            self.report(
                "approval_nested",
                f"Approval node '{name}' is inside a loop or map, where a run cannot pause.",
                "Move the human_approval node after the loop or map.",
                (*scope.loc, name),
                name,
            )
        value = self.value_type(spec.input, name, scope, f"node '{name}' input")
        pn.output_type = object_of(
            {
                "approved": FieldSpec(type="boolean"),
                "value": value or FieldSpec(),
                "note": FieldSpec(type="string", required=False),
            }
        )

    def parallel_node(self, name: str, spec: ParallelNode, scope: _Scope, pn: PlanNode) -> None:
        pn.output_type = self.value_type(spec.input, name, scope, f"node '{name}' input")

    def merge_node(self, name: str, spec: MergeNode, scope: _Scope, pn: PlanNode) -> None:
        """A merge gives the outputs of the steps before it, by name or as a list."""
        preds = pn.preds
        if not preds:
            self.report(
                "merge_without_inputs",
                f"Merge node '{name}' has no incoming edges.",
                "Connect the branches it should combine.",
                (*scope.loc, name),
                name,
            )
        pn.output_type = (
            object_of({p: scope.types.get(p) or FieldSpec() for p in preds})
            if spec.mode == "object"
            else FieldSpec(type="array")
        )

    def input_node(self, name: str, spec: InputNode, scope: _Scope, pn: PlanNode) -> None:
        pn.output_type = object_of(dict(self.flow.inputs))

    def output_node(self, name: str, spec: OutputNode, scope: _Scope, pn: PlanNode) -> None:
        for key, value in spec.values.items():
            self.value_type(value, name, scope, f"node '{name}' value '{key}'")
        pn.output_type = FieldSpec(type="object", properties={})

    def router(self, name: str, spec: RouterNode, scope: _Scope, pn: PlanNode) -> None:
        """Rules and default must pick from the router's own agents."""
        agents: dict[str, AgentBody] = {}
        for agent_id in spec.agents:
            agent = self.check_library_agent(agent_id, name, scope)
            if agent is not None:
                agents[agent_id] = agent
        exprs = []
        for index, rule in enumerate(spec.rules):
            if rule.agent not in spec.agents:
                self.report(
                    "router_rule_agent",
                    f"Router '{name}' rule {index + 1} picks "
                    f"'{rule.agent}', which is not in its agents list.",
                    "Add the agent to agents:, or fix the rule.",
                    (*scope.loc, name),
                    name,
                )
            exprs.append(
                self.expression(rule.when, name, scope, f"router '{name}' rule {index + 1}")
            )
        pn.exprs = tuple(e for e in exprs if e is not None)
        if spec.default is not None and spec.default not in spec.agents:
            self.report(
                "router_default",
                f"Router '{name}' default '{spec.default}' is not in its agents list.",
                "Add it to agents:, or change default.",
                (*scope.loc, name),
                name,
            )
        model_name = spec.model or DEFAULT_ROUTER_MODEL
        needs_model = not (spec.rules and spec.default)
        if needs_model or spec.model is not None:
            pn.model = self.model(model_name, name, scope, "model")
        self.value_type(spec.input, name, scope, f"node '{name}' input")
        pn.agents = agents
        pn.output_type = _common_output([a.output_type() for a in agents.values()])

    def http(self, name: str, spec: HttpNode, scope: _Scope) -> None:
        """Check the address and what is sent. The run checks again what may be reached."""
        loc = (*scope.loc, name, "url")
        if not spec.url.startswith(("https://", "http://")):
            self.report(
                "bad_url",
                f"HTTP node '{name}' url must start with https://.",
                "Write the full address, e.g. https://api.example.com/items.",
                loc,
                name,
            )
        elif spec.url.startswith("http://") and spec.auth is not None:
            self.report(
                "insecure_secret",
                f"HTTP node '{name}' would send secret '{spec.auth.secret}' over plain http://.",
                "Use https://, so the key cannot be read on the way.",
                loc,
                name,
            )
        else:
            if spec.url.startswith("http://"):
                self.report(
                    "insecure_url",
                    f"HTTP node '{name}' uses plain http://.",
                    "Use https:// so the request cannot be read or changed on the way.",
                    loc,
                    name,
                    "warning",
                )
            self._check_host(name, spec.url, loc)
        if spec.max_bytes > MAX_VALUE_BYTES:
            self.report(
                "max_bytes",
                f"HTTP node '{name}' accepts {spec.max_bytes:,} bytes, but the result of a step "
                f"can hold {MAX_VALUE_BYTES:,} at most.",
                f"Set max_bytes to {MAX_VALUE_BYTES} or less, and ask the API for less at a time.",
                (*scope.loc, name, "max_bytes"),
                name,
                "warning",
            )
        for part in (spec.query, spec.body):
            self.value_type(part, name, scope, f"node '{name}'")
        if spec.auth is not None:
            self.used_secrets.setdefault(spec.auth.secret, f"HTTP node '{name}'")
            if is_provider_key(self.project, spec.auth.secret):
                self.report(
                    "model_key",
                    f"HTTP node '{name}' would send '{spec.auth.secret}', a model provider's key.",
                    "Model keys are only sent to their model provider. Store a separate key for "
                    "this request with: texo secrets set <name> --host <host>",
                    (*scope.loc, name, "auth"),
                    name,
                )

    def _check_host(self, name: str, url: str, loc: tuple[str | int, ...]) -> None:
        """Warn about an address that will be refused when the step runs: it never changes."""
        try:
            host = check_url(url, has_secret=False, node=name, what=f"HTTP node '{name}'").host
        except RunError as error:
            self.report("bad_url", error.message, error.fix, loc, name, "warning")
            return
        if not host_allowed(host, self.flow.permissions.network):
            self.report(
                "host_not_allowed",
                f"HTTP node '{name}' will be refused: {host} is not in permissions.network.",
                f"If this is intended, add to this flow: permissions: {{network: [{host}]}}",
                loc,
                name,
                "warning",
            )

    def branch_edges(self, name: str, spec: BranchNode, scope: _Scope) -> None:
        """The cases of a branch and the edges that leave it must name the same steps."""
        targets = [c.goto for c in spec.cases] + ([spec.default] if spec.default else [])
        succs = set(scope.succs.get(name, ()))
        for target in targets:
            if target not in scope.ids:
                self.report(
                    "unknown_node",
                    f"Branch '{name}' goes to unknown node '{target}'.",
                    ("Fix the target." + _suggest(target, scope.ids)).strip(),
                    (*scope.loc, name),
                    name,
                )
            elif target not in succs:
                self.report(
                    "branch_edge",
                    f"Branch '{name}' goes to '{target}', but there is no edge [{name}, {target}].",
                    f"Add the edge [{name}, {target}].",
                    (*scope.loc, name),
                    name,
                )
        for target in sorted(succs - set(targets)):
            self.report(
                "branch_edge",
                f"Edge [{name}, {target}] has no matching case in branch '{name}'.",
                f"Add a case with goto: {target}, or set default: {target}.",
                (*scope.loc, name),
                name,
            )

    def map_node(self, name: str, spec: MapNode, scope: _Scope, pn: PlanNode) -> None:
        """Check the list, and compile the step that runs for each of its items (``$item``)."""
        over: FieldSpec | None = None
        try:
            ref = parse_ref(spec.over)
        except ValueError:
            ref = None
        if ref is None:
            self.report(
                "map_over",
                f"Map node '{name}' must take 'over' from a reference.",
                "Use over: $<node>.<list field>.",
                (*scope.loc, name, "over"),
                name,
            )
        else:
            over = self.check_ref(ref, name, scope, f"map node '{name}' over")
            if over is not None and over.kind not in {"array", "any"}:
                self.report(
                    "map_not_list",
                    f"Map node '{name}' runs over {spec.over}, which is {over.kind}, not a list.",
                    "Point 'over' at a list (array) field.",
                    (*scope.loc, name, "over"),
                    name,
                )
        item: FieldSpec | bool | None = over.items if over is not None and over.items else True
        inner = _Scope(
            loc=(*scope.loc, name),
            ids=[],  # the step cannot read itself: $node is a step outside with that name
            item=item,
            outer_types=scope.seen_inside(name),
            outer_all={*scope.outer_all, *scope.ids},
            loop_input=scope.loop_input,
            loop_types=scope.loop_types,
        )
        inner.preds = {"node": {}}
        inner.ancestors = {"node": set()}
        step = self.node("node", spec.node, inner)
        pn.body = Plan(name=f"{name}.node", nodes={"node": step}, order=("node",))
        pn.output_type = FieldSpec(type="array", items=step.output_type or FieldSpec())

    def loop(self, name: str, spec: LoopNode, scope: _Scope, pn: PlanNode) -> None:
        """Compile the steps of one round, and the condition that ends the loop."""
        if "rounds" in spec.nodes:
            self.report(
                "reserved_name",
                f"Loop '{name}' has a step named 'rounds', which is where a loop puts the number "
                "of its rounds.",
                "Give the step another name.",
                (*scope.loc, name, "nodes", "rounds"),
                name,
            )
        loop_input = self.value_type(spec.input, name, scope, f"loop '{name}' input")
        inner = _Scope(
            loc=(*scope.loc, name, "nodes"),
            ids=list(spec.nodes),
            outer_types=scope.seen_inside(name),
            outer_all={*scope.outer_all, *scope.ids},
            item=scope.item,
            loop_input=loop_input if loop_input is not None else True,
            loop_types=dict.fromkeys(spec.nodes),
        )
        body = self.compile_graph(inner, spec.nodes, spec.edges, f"{name}")
        if body is None:
            return
        inner.loop_types = dict(inner.types)
        if spec.until is not None:
            until_scope = _Scope(
                loc=(*scope.loc, name),
                ids=[*inner.ids, "__until__"],
                types=inner.types,
                outer_types=inner.outer_types,
                outer_all=inner.outer_all,
                item=inner.item,
                loop_input=inner.loop_input,
                loop_types=inner.loop_types,
            )
            until_scope.ancestors = {"__until__": set(inner.ids)}
            expr = self.expression(spec.until, "__until__", until_scope, f"loop '{name}' until")
            pn.exprs = (expr,) if expr is not None else ()
        pn.body = body
        pn.output_type = object_of(
            {
                "rounds": FieldSpec(type="integer"),
                **{k: v or FieldSpec() for k, v in inner.types.items()},
            }
        )

    def _check_template(
        self, template: str, name: str, scope: _Scope, field_name: str, given: Any
    ) -> None:
        """Report a template that cannot be filled in, and names that ``given`` does not have."""
        from jinja2 import TemplateSyntaxError  # noqa: PLC0415 - imported lazily (lightweight)

        from texoflow.runtime.templates import names_used  # noqa: PLC0415

        loc = (*scope.loc, name, field_name)
        try:
            names = names_used(template)
        except (RecursionError, MemoryError):
            self.report(
                "bad_template",
                f"The {field_name} of '{name}' is nested too deeply to read.",
                "Simplify the template.",
                loc,
                name,
            )
            return
        except TemplateSyntaxError as exc:
            self.report(
                "bad_template",
                f"The {field_name} of '{name}' is not a valid template: "
                f"{(exc.message or 'unknown').rstrip('.')}.",
                "Check the {{ }} and {% %} tags.",
                loc,
                name,
            )
            return
        if given is not None and not isinstance(given, Mapping):
            return  # its fields are known when it runs
        known = {"input", *(given or {})}
        for unknown in sorted(names - known):
            self.report(
                "unknown_name",
                f"The {field_name} of '{name}' uses '{unknown}', which its input does not have.",
                f"Add '{unknown}' to input: on this step, or correct the name."
                + _suggest(unknown, known),
                loc,
                name,
                severity="warning",  # "is defined" and default() may ask for a name on purpose
            )

    # ---------------------------------------------------------------- graph

    def compile_graph(
        self, scope: _Scope, nodes: Mapping[str, Node], edges: list[Edge], name: str
    ) -> Plan | None:
        """The plan of a workflow or of the steps in a loop. None if its edges form a circle."""
        order = self.graph(scope, edges, nodes)
        if order is None:
            return None
        plan_nodes: dict[str, PlanNode] = {}
        for node_id in order:
            pn = self.node(node_id, nodes[node_id], scope)
            pn.branches = frozenset(p for p in pn.preds if isinstance(nodes[p], BranchNode))
            scope.types[node_id] = pn.output_type
            plan_nodes[node_id] = pn
        return Plan(name=name, nodes=plan_nodes, order=order)

    def run(self) -> CompileResult:
        try:
            return self._run()
        except _TooManyProblemsError:
            return CompileResult(None, self.diagnostics)

    def _run(self) -> CompileResult:
        """All checks, in the order in which a person would look for problems."""
        flow = self.flow
        scope = _Scope(loc=("nodes",), ids=list(flow.nodes))
        plan = self.compile_graph(scope, flow.nodes, flow.edges, flow.name)
        if plan is None:
            return CompileResult(None, self.diagnostics)
        plan.outputs = self.outputs(scope, plan)
        self.check_secrets()
        plan.secrets = frozenset(flow.permissions.secrets)
        self.check_trifecta(plan)
        for node_id, node in flow.nodes.items():
            self.check_hidden(node.model_dump(), f"step '{node_id}'", ("nodes", node_id), node_id)
        self.check_hidden(
            flow.model_dump(exclude={"nodes"}), "workflow's settings", ("description",)
        )
        self.check_defaults(flow.inputs, "inputs", "Input")
        self.check_defaults(flow.outputs, "outputs", "Output")
        return CompileResult(plan, self.diagnostics, self.servers)

    def check_defaults(self, fields: Mapping[str, FieldSpec], part: str, word: str) -> None:
        """Report each ``default:`` of the workflow's inputs or outputs that does not fit."""
        for name, field_spec in fields.items():
            if field_spec.default is None:
                continue
            if problems(field_spec.default, field_spec):
                self.report(
                    "bad_default",
                    f"{word} '{name}' default does not match its type {field_spec.kind}.",
                    "Change the default or the type.",
                    (part, name),
                    None,
                )
                continue
            try:
                ensure_json(field_spec.default, f"{word} '{name}' default")
            except RunError as error:  # .nan or .inf: a run with it could not be saved
                fix = "Use plain values. A number may not be .nan or .inf."
                self.report("bad_default", error.message, fix, (part, name), None)

    def outputs(self, scope: _Scope, plan: Plan) -> dict[str, Any]:
        """Where each output comes from: its own ``from:``, or a step of type ``output``."""
        sources: dict[str, Any] = {}
        setters: dict[str, str] = {}
        for node_id in plan.order:
            spec = plan.nodes[node_id].spec
            if isinstance(spec, OutputNode):
                for key, value in spec.values.items():
                    if key not in self.flow.outputs:
                        self.report(
                            "undeclared_output",
                            f"Output node '{node_id}' sets '{key}', "
                            "which is not declared under outputs.",
                            f"Declare '{key}' under outputs:, with its type.",
                            ("nodes", node_id),
                            node_id,
                        )
                    if key in setters:
                        self.report(
                            "output_twice",
                            f"Output '{key}' is set by both '{setters[key]}' and '{node_id}'.",
                            "Set it in one place.",
                            ("nodes", node_id),
                            node_id,
                        )
                    setters[key] = node_id
                    sources[key] = value
        everything = _Scope(loc=("outputs",), ids=[*scope.ids, _OUTPUTS], types=scope.types)
        everything.ancestors = {_OUTPUTS: set(scope.ids)}
        for key, out in self.flow.outputs.items():
            if out.source is not None:
                if key in setters:
                    self.report(
                        "output_twice",
                        f"Output '{key}' has 'from' and is also set by '{setters[key]}'.",
                        "Use one of them.",
                        ("outputs", key),
                    )
                produced = self.value_type(out.source, _OUTPUTS, everything, f"output '{key}'")
                sources[key] = out.source
            elif key in setters:
                produced = None
            else:
                self.report(
                    "output_without_source",
                    f"Output '{key}' is never set.",
                    f"Add 'from: $<node>.<field>' to outputs.{key}, or an output node.",
                    ("outputs", key),
                )
                continue
            if out.source is not None and not compatible(produced, out):
                have = produced.kind if produced else "any"
                self.report(
                    "type_mismatch",
                    f"Output '{key}' is declared {out.kind} but {out.source} is {have}.",
                    "Change the declared type or the source.",
                    ("outputs", key),
                )
        return sources

    def check_trifecta(self, plan: Plan) -> None:
        """Untrusted content, private data and a way out on one path: refused unless accepted."""
        from texoflow.security.trifecta import find_trifecta  # noqa: PLC0415 - avoids a cycle

        accepted = (self.flow.accept_risk or {}).get("trifecta")
        for finding in find_trifecta(
            plan,
            self.flow.inputs,
            self.project,
            self.library,
            private_network=self.flow.permissions.private_network,
        ):
            if accepted:
                self.report(
                    "trifecta",
                    f"{finding.message} (Accepted: {accepted})",
                    "Accepted with accept_risk.trifecta; review this whenever the flow changes.",
                    finding.path,
                    finding.node,
                    severity="warning",
                )
            else:
                self.report("trifecta", finding.message, finding.fix, finding.path, finding.node)

    def check_secrets(self) -> None:
        declared = set(self.flow.permissions.secrets)
        for secret, used_by in sorted(self.used_secrets.items()):
            if secret not in declared:
                self.report(
                    "undeclared_secret",
                    f"Secret '{secret}' is used by {used_by} but not declared.",
                    f"Add '{secret}' to permissions.secrets in this flow.",
                    ("permissions",),
                )


_Handler = Callable[[_Compiler, str, Any, _Scope, PlanNode], None]
_HANDLERS: dict[type, _Handler] = {
    AgentNode: _Compiler.agent_node,
    RouterNode: _Compiler.router,
    LlmNode: _Compiler.llm_node,
    ToolNode: _Compiler.tool_node,
    HttpNode: _Compiler.http_node,
    BranchNode: _Compiler.branch_node,
    MapNode: _Compiler.map_node,
    LoopNode: _Compiler.loop,
    TransformNode: _Compiler.transform_node,
    HumanApprovalNode: _Compiler.approval_node,
    ParallelNode: _Compiler.parallel_node,
    MergeNode: _Compiler.merge_node,
    InputNode: _Compiler.input_node,
    OutputNode: _Compiler.output_node,
}


def _ref_key(node: ast.expr) -> str:
    """``$a.b.c`` for a reference in a condition, or an empty text for anything else."""
    parts: list[str] = []
    while True:
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            parts.append(str(node.slice.value))
            node = node.value
        elif isinstance(node, ast.Name):
            return "$" + ".".join([node.id, *reversed(parts)])
        else:
            return ""


def _literals(node: ast.expr) -> list[Any]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.List | ast.Tuple):
        return [
            e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)
        ]
    return []


def _common_output(types: list[FieldSpec]) -> FieldSpec | None:
    """Fields every candidate agent returns (what a router's output can safely offer)."""
    if not types:
        return None
    common = set(types[0].properties or {})
    for spec in types[1:]:
        common &= set(spec.properties or {})
    first = types[0].properties or {}
    return object_of({k: first[k] for k in first if k in common})


def compile_flow(
    flow: FlowSpec, project: Project, *, file: Path | None = None, tree: CommentedMap | None = None
) -> CompileResult:
    """Check a flow against its project and build the run plan."""
    return _Compiler(flow, project, file, tree).run()


def compile_document(doc: Document[FlowSpec], project: Project) -> CompileResult:
    """Compile a loaded flow file; diagnostics carry file and line numbers."""
    return compile_flow(doc.model, project, file=doc.path, tree=doc.tree)
