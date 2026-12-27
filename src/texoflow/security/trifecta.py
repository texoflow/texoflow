"""The lethal-trifecta check: untrusted content, private data and a way out, in one path.

A model that reads untrusted content (a web page, an email, a ticket) can be steered by it. If
the same path also holds private data and can send data out, an attacker can make the model
leak that data. This check follows data through the flow's references and reports:

* an agent that holds all three itself (untrusted input or tools, private data or tools, and an
  outbound tool or network access);
* an outbound step (``http`` node, outbound tool) that receives private data together with
  output from a model that saw untrusted content.

Labels, per value: ``untrusted`` (from ``trust: untrusted`` inputs, ``output_trust: untrusted``
tools, http responses), ``private`` (``sensitivity: private`` inputs, ``reads_private`` tools,
file access, authenticated http responses), ``steered`` (written by a model that saw untrusted
content) and ``unchecked`` (untrusted, and no person has approved it). ``trust`` and
``sensitivity`` count at any depth, and in an agent's ``input_schema`` and an agent's, model's or
tool's ``output_schema`` too.

A ``human_approval`` node clears ``steered`` and ``unchecked``: a person has seen the value, so it
may be sent. It stays ``untrusted``: a model that reads it later may still be steered by it.
Labels only ever add up, so mixing an approved value with another one never hides the other's.
Deterministic steps pass labels through. Model provider calls are not outbound channels here.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from texoflow.compile.plan import Plan, PlanNode
from texoflow.project import Project
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import Ref, parse_ref
from texoflow.spec.fields import FieldSpec, Labels, field_labels
from texoflow.spec.nodes import (
    AgentNode,
    HttpNode,
    HumanApprovalNode,
    InputNode,
    LlmNode,
    MapNode,
    MergeNode,
    RouterNode,
    ToolNode,
)

UNTRUSTED, PRIVATE = "untrusted", "private"
STEERED, UNCHECKED = "steered", "unchecked"
Taint = dict[str, frozenset[str]]
"""Label -> where it came from ("input 'ticket'", "tool 'read_email'")."""


@dataclass(frozen=True)
class Finding:
    """A place where the three meet, with its position in the file."""

    node: str
    path: tuple[str | int, ...]
    message: str
    fix: str


def _refs(value: Any) -> list[Ref]:
    """References anywhere in a node's fields; free text that merely starts with $ is skipped."""
    found: list[Ref] = []
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                ref = parse_ref(item)
            except ValueError:
                ref = None
            if ref is not None:
                found.append(ref)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def _merge(*parts: Mapping[str, Iterable[str]]) -> Taint:
    out: dict[str, set[str]] = {}
    for part in parts:
        for label, origins in part.items():
            out.setdefault(label, set()).update(origins)
    return {k: frozenset(v) for k, v in out.items() if v}


def _source(untrusted: Collection[str], private: Collection[str]) -> Taint:
    """The labels of content from these origins, before any person has checked it."""
    return _merge({UNTRUSTED: untrusted, UNCHECKED: untrusted, PRIVATE: private})


def _schema_labels(
    fields: Mapping[str, FieldSpec] | None, owner: str, path: tuple[str, ...] = ()
) -> Labels:
    """A schema's labels, named for messages: ``agent 'Mailer' input 'mail.body'``."""
    found = field_labels(fields, path)
    return Labels(
        frozenset(f"{owner} '{name}'" for name in found.untrusted),
        frozenset(f"{owner} '{name}'" for name in found.private),
    )


def _agent_input(agents: Iterable[AgentBody]) -> Taint:
    """What the agents' own ``input_schema`` says about the content they are given."""
    return _merge(
        *(_source(*_schema_labels(a.input_schema, f"agent '{a.name}' input")) for a in agents)
    )


def _names(origins: Iterable[str]) -> str:
    items = sorted(origins)
    return ", ".join(items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")


@dataclass(frozen=True)
class _Caps:
    """What a tool or an agent can do that matters here, with the names of what does it."""

    untrusted: frozenset[str] = frozenset()
    private: frozenset[str] = frozenset()
    outbound: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Scope:
    """What references mean inside one graph, as ``runtime.values.Scope`` resolves them."""

    results: dict[str, Taint | None] = field(default_factory=dict)
    """Steps by id, a graph's own replacing outer ones. None is an input node: reading its
    fields is reading the flow's inputs, which are labelled one by one."""
    item: Taint = field(default_factory=dict)
    """``$item``: replaced by a map only."""
    loop: Taint = field(default_factory=dict)
    """``$loop``: replaced by a loop only."""


class _Checker:
    """Follows labels through a workflow, step by step, and notes where all three come together."""

    def __init__(
        self,
        inputs: Mapping[str, FieldSpec],
        project: Project,
        library: Mapping[str, AgentSpec],
        *,
        private_network: bool,
    ) -> None:
        self.inputs = inputs
        self.private_network = private_network
        """Whether local addresses can be reached: what servers there answer is private. Many
        need no login, because only people inside can reach them."""
        self.project = project
        self.library = library
        self.findings: list[Finding] = []
        self.settled: dict[tuple[str | int, ...], Taint] = {}
        """What ``$loop`` held when a loop was last checked, by the loop's path."""
        self.provider_secrets = {
            p.secret for p in project.config.providers.values() if p.secret is not None
        }

    # ------------------------------------------------------------ sources

    def input_taint(self, path: tuple[str, ...]) -> Taint:
        """Labels of ``$inputs.<path>``; no path (or an unknown name) means every input."""
        return _source(*_schema_labels(self.inputs, "input", path))

    def tool_caps(self, names: Iterable[str]) -> _Caps:
        """What these tools can do, by their labels in ``texo.toml``."""
        untrusted: set[str] = set()
        private: set[str] = set()
        outbound: set[str] = set()
        for name in names:
            config = self.project.config.tools.get(name)
            if config is None:
                continue
            labels = _schema_labels(config.output_schema, f"tool '{name}' output")
            untrusted |= labels.untrusted
            private |= labels.private
            if config.output_trust == UNTRUSTED:
                untrusted.add(f"tool '{name}'")
            if config.reads_private:
                private.add(f"tool '{name}'")
            if config.outbound:
                outbound.add(f"tool '{name}'")
        return _Caps(frozenset(untrusted), frozenset(private), frozenset(outbound))

    def agent_caps(self, agent: AgentBody) -> _Caps:
        """Everything an agent can do, its delegates included."""
        untrusted: set[str] = set()
        private: set[str] = set()
        outbound: set[str] = set()
        stack: list[AgentBody] = [agent]
        seen: set[str] = set()
        while stack:
            body = stack.pop()
            caps = self.tool_caps(body.tools)
            untrusted |= caps.untrusted
            private |= caps.private
            outbound |= caps.outbound
            label = f"agent '{body.name}'"
            if body.permissions.files.read or body.permissions.files.write:
                private.add(f"{label} file access")
            for name in body.permissions.secrets:
                if name not in self.provider_secrets:  # a model key pays for calls, no more
                    private.add(f"{label} secret '{name}'")
            if body.permissions.network:
                outbound.add(f"{label} network access")
                if body.permissions.private_network and self.private_network:
                    private.add(f"{label} local network access")
            for delegate in body.delegates:
                if delegate not in seen and delegate in self.library:
                    seen.add(delegate)
                    helper = self.library[delegate]
                    stack.append(helper)
                    # The caller writes what a delegate is given and reads what it returns.
                    given = _schema_labels(helper.input_schema, f"agent '{helper.name}' input")
                    back = _schema_labels(helper.output_schema, f"agent '{helper.name}' output")
                    untrusted |= given.untrusted | back.untrusted
                    private |= given.private | back.private
        return _Caps(frozenset(untrusted), frozenset(private), frozenset(outbound))

    # ------------------------------------------------------------ flow

    def plan(self, plan: Plan, path: tuple[str | int, ...], around: _Scope) -> list[Taint]:
        """The taint of every node's output, in run order; ``around`` is what the graph sees."""
        scope = replace(around, results=dict(around.results))
        before: dict[str, set[str]] = {}
        taints: list[Taint] = []
        for node_id in plan.order:
            pn = plan.nodes[node_id]
            before[node_id] = {step for p in pn.preds for step in (p, *before[p])}
            incoming = self.incoming(pn, scope)
            if pn.body is None:
                taint = self.node(pn, incoming, (*path, node_id))
            else:
                body = self.around_body(plan, node_id, before[node_id], around, scope)
                taint = self.repeat(pn, pn.body, incoming, (*path, node_id), body)
            scope.results[node_id] = None if isinstance(pn.spec, InputNode) else taint
            taints.append(taint)
        return taints

    def around_body(
        self, plan: Plan, node_id: str, before: set[str], around: _Scope, scope: _Scope
    ) -> _Scope:
        """What the body of the loop or map ``node_id`` sees: the steps that ran before it.

        A step beside it may share its id with one further out. Which of the two the body reads
        depends on which has finished, so the name carries the labels of both: ``$loop`` holds
        those of every step in this graph (only a loop body can have steps further out).
        """
        results = {**around.results, **{step: scope.results[step] for step in before}}
        for name in (plan.nodes.keys() - before - {node_id}) & around.results.keys():
            results[name] = _merge(self.read(Ref(name), around), scope.loop)
        return replace(scope, results=results)

    def read(self, ref: Ref, scope: _Scope) -> Taint:
        """The labels on the value of one reference."""
        if ref.root == "item":
            return scope.item
        if ref.root == "loop":
            return scope.loop
        if ref.root != "inputs":
            taint = scope.results.get(ref.root, {})
            if taint is not None:
                return taint
        return self.input_taint(ref.path)

    def incoming(self, pn: PlanNode, scope: _Scope) -> Taint:
        data = pn.spec.model_dump(exclude={"node", "nodes", "edges", "agent"})
        refs = _refs(data)
        if isinstance(pn.spec, MergeNode):
            refs.extend(Ref(p) for p in pn.preds)
        return _merge(*(self.read(ref, scope) for ref in refs))

    def node(  # noqa: PLR0911 - one branch per node kind reads best
        self, pn: PlanNode, incoming: Taint, path: tuple[str | int, ...]
    ) -> Taint:
        """What the output of a step carries, given what comes into it."""
        spec = pn.spec
        if isinstance(spec, AgentNode | RouterNode | LlmNode):
            agents = [pn.agent] if pn.agent is not None else list(pn.agents.values())
            incoming = _merge(incoming, _agent_input(agents))
            # Read by the runtime: the model gets this node's input inside <untrusted> tags.
            pn.untrusted_input = UNTRUSTED in incoming or STEERED in incoming
            if isinstance(spec, LlmNode):
                labels = _schema_labels(spec.output_schema, f"node '{pn.id}' output")
                return self.model_output(pn.id, _merge(incoming, _source(*labels)))
            return self.agent(pn.id, agents, incoming, path)
        if isinstance(spec, ToolNode):
            return self.tool(pn.id, spec, incoming, path)
        if isinstance(spec, HttpNode):
            return self.http(pn.id, spec, incoming, path)
        if isinstance(spec, InputNode):
            return self.input_taint(())
        if isinstance(spec, HumanApprovalNode) and spec.on_reject == "stop":
            # With on_reject: continue, a value the person refused would still flow on.
            return {k: v for k, v in incoming.items() if k not in {STEERED, UNCHECKED}}
        return incoming

    def repeat(
        self, pn: PlanNode, body: Plan, incoming: Taint, path: tuple[str | int, ...], scope: _Scope
    ) -> Taint:
        """A loop or map: everything its body can produce, over all rounds or items."""
        if isinstance(pn.spec, MapNode):  # its one step is called 'node', as in the file
            return _merge(incoming, *self.plan(body, path, replace(scope, item=incoming)))
        # $loop.last feeds a round's output into the next round. An enclosing loop comes here
        # again and again: carrying on from the last result keeps that from doubling the work
        # with every level of nesting.
        seen = _merge(incoming, self.settled.get(path, {}))
        while True:  # this ends: labels only ever add up, and there are only so many
            inner = replace(scope, loop=seen)
            widened = _merge(seen, *self.plan(body, (*path, "nodes"), inner))
            if widened == seen:
                self.settled[path] = seen
                return seen
            seen = widened

    def model_output(self, node: str, incoming: Taint) -> Taint:
        if UNTRUSTED in incoming or STEERED in incoming:
            return _merge(incoming, {STEERED: {f"node '{node}'"}})
        return incoming

    def agent(
        self, node: str, agents: list[AgentBody], incoming: Taint, path: tuple[str | int, ...]
    ) -> Taint:
        """A step that runs one of these agents. An agent can be all three in one."""
        caps = _Caps()
        for agent in agents:
            more = self.agent_caps(agent)
            caps = _Caps(
                caps.untrusted | more.untrusted,
                caps.private | more.private,
                caps.outbound | more.outbound,
            )
        exposed = (
            incoming.get(UNTRUSTED, frozenset())
            | incoming.get(STEERED, frozenset())
            | caps.untrusted
        )
        private = incoming.get(PRIVATE, frozenset()) | caps.private
        if exposed and private and caps.outbound:
            self.findings.append(
                Finding(
                    node,
                    path,
                    f"Node '{node}' is a lethal trifecta: its agent reads untrusted content "
                    f"({_names(exposed)}), has private data ({_names(private)}) and can send "
                    f"data out ({_names(caps.outbound)}). Injected text could make it leak the "
                    "private data.",
                    "Remove one of the three (an untrusted source, the private data, or the "
                    "outbound tool or network access), or split the agent so a human_approval "
                    "node sits between reading and sending. If the risk is understood, set "
                    "accept_risk: {trifecta: <why>} on the flow.",
                )
            )
        labels = [_schema_labels(a.output_schema, f"agent '{a.name}' output") for a in agents]
        result = _merge(
            incoming, _source(caps.untrusted, caps.private), *(_source(*found) for found in labels)
        )
        return self.model_output(node, result)

    def sink(
        self, node: str, kind: str, incoming: Taint, extra_private: set[str], path: Any
    ) -> None:
        """A step that sends data out: may what a model wrote decide where private data goes?"""
        steered = incoming.get(STEERED, frozenset())
        private = incoming.get(PRIVATE, frozenset()) | extra_private
        if steered and private:
            self.findings.append(
                Finding(
                    node,
                    path,
                    f"{kind} '{node}' sends data out that combines private data "
                    f"({_names(private)}) with output from a model ({_names(steered)}) that "
                    f"read untrusted content ({_names(incoming.get(UNTRUSTED, ()))}). Injected "
                    "text could make it leak the private data.",
                    f"Add a human_approval node before '{node}' and pass the approved value, or "
                    "remove the untrusted source or the private data from this path. If the "
                    "risk is understood, set accept_risk: {trifecta: <why>} on the flow.",
                )
            )

    def tool(self, node: str, spec: ToolNode, incoming: Taint, path: Any) -> Taint:
        """A tool step. One that sends data out is checked as a way out."""
        caps = self.tool_caps([spec.tool])
        if caps.outbound:
            private = incoming.get(PRIVATE, frozenset()) | caps.private
            unchecked = incoming.get(UNCHECKED, frozenset())
            if STEERED in incoming or not (private and unchecked):
                self.sink(node, "Tool node", incoming, set(caps.private), path)
            else:
                # No model between them, but a tool argument (an address, a recipient) may
                # come straight from untrusted text and choose where the private data goes.
                self.findings.append(
                    Finding(
                        node,
                        path,
                        f"Tool node '{node}' sends private data ({_names(private)}) out "
                        f"together with untrusted content ({_names(unchecked)}), which may "
                        "decide where the data goes.",
                        f"Add a human_approval node before '{node}' and pass the approved value, "
                        "or keep untrusted content out of this tool's input. If the risk is "
                        "understood, set accept_risk: {trifecta: <why>} on the flow.",
                    )
                )
        return _merge(incoming, _source(caps.untrusted, caps.private))

    def http(self, node: str, spec: HttpNode, incoming: Taint, path: Any) -> Taint:
        self.sink(node, "HTTP node", incoming, set(), path)
        private = [f"http node '{node}' (authenticated)"] if spec.auth is not None else []
        if self.private_network:
            private.append(f"http node '{node}' (may reach the local network)")
        return _merge(incoming, _source([f"http node '{node}' response"], private))


def agent_trifecta(
    agent: AgentBody, project: Project, library: Mapping[str, AgentSpec]
) -> Finding | None:
    """For an agent run on its own: whether it holds all three legs by itself."""
    checker = _Checker({}, project, library, private_network=True)  # the agent's word counts
    checker.agent(agent.name, [agent], _agent_input([agent]), ())
    return checker.findings[0] if checker.findings else None


def find_trifecta(
    plan: Plan,
    inputs: Mapping[str, FieldSpec],
    project: Project,
    library: Mapping[str, AgentSpec],
    *,
    private_network: bool,
) -> list[Finding]:
    """Every place in a compiled flow where the three legs meet.

    Also marks each model node whose input is untrusted (``PlanNode.untrusted_input``).
    """
    checker = _Checker(inputs, project, library, private_network=private_network)
    checker.plan(plan, ("nodes",), _Scope())
    unique: dict[tuple[str | int, ...], Finding] = {}
    for finding in checker.findings:  # a loop body is checked once per round: keep the widest
        unique[finding.path] = finding
    return list(unique.values())


__all__ = ["Finding", "agent_trifecta", "find_trifecta"]
