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
file access, authenticated http responses) and ``steered`` (written by a model that saw
untrusted content). A ``human_approval`` node clears ``steered``: a person has seen the value.
Deterministic steps pass labels through. Model provider calls are not outbound channels here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from texoflow.compile.plan import Plan, PlanNode
from texoflow.project import Project
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import Ref, parse_ref
from texoflow.spec.fields import FieldSpec
from texoflow.spec.nodes import (
    AgentNode,
    HttpNode,
    HumanApprovalNode,
    InputNode,
    LlmNode,
    LoopNode,
    MapNode,
    MergeNode,
    RouterNode,
    ToolNode,
)

UNTRUSTED, PRIVATE, STEERED = "untrusted", "private", "steered"
Taint = dict[str, frozenset[str]]
"""Label -> where it came from ("input 'ticket'", "tool 'read_email'")."""


@dataclass(frozen=True)
class Finding:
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


def _names(origins: Iterable[str]) -> str:
    items = sorted(origins)
    return ", ".join(items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")


@dataclass(frozen=True)
class _Caps:
    untrusted: frozenset[str] = frozenset()
    private: frozenset[str] = frozenset()
    outbound: frozenset[str] = frozenset()


class _Checker:
    def __init__(
        self, inputs: Mapping[str, FieldSpec], project: Project, library: Mapping[str, AgentSpec]
    ) -> None:
        self.inputs = inputs
        self.project = project
        self.library = library
        self.findings: list[Finding] = []
        self.input_nodes: set[str] = set()
        self.provider_secrets = {
            p.secret for p in project.config.providers.values() if p.secret is not None
        }

    # ------------------------------------------------------------ sources

    def input_taint(self, name: str | None) -> Taint:
        # `$inputs` on its own (or an unknown name) means every input.
        names = [name] if name is not None and name in self.inputs else list(self.inputs)
        fields = [self.inputs[n] for n in names]
        out: dict[str, set[str]] = {}
        for field_name, spec in zip(names, fields, strict=True):
            if spec.trust == UNTRUSTED:
                out.setdefault(UNTRUSTED, set()).add(f"input '{field_name}'")
            if spec.sensitivity == "private":
                out.setdefault(PRIVATE, set()).add(f"input '{field_name}'")
        return _merge(out)

    def tool_caps(self, names: Iterable[str]) -> _Caps:
        untrusted: set[str] = set()
        private: set[str] = set()
        outbound: set[str] = set()
        for name in names:
            config = self.project.config.tools.get(name)
            if config is None:
                continue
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
            for delegate in body.delegates:
                if delegate not in seen and delegate in self.library:
                    seen.add(delegate)
                    stack.append(self.library[delegate])
        return _Caps(frozenset(untrusted), frozenset(private), frozenset(outbound))

    # ------------------------------------------------------------ flow

    def plan(
        self,
        plan: Plan,
        path: tuple[str | int, ...],
        outer: Taint,
        out: dict[str, Taint] | None = None,
    ) -> dict[str, Taint]:
        """Taint of every node's output; ``outer`` is what ``$item`` / ``$loop`` refer to."""
        out = {} if out is None else out
        for node_id in plan.order:
            if isinstance(plan.nodes[node_id].spec, InputNode):
                self.input_nodes.add(node_id)
            pn = plan.nodes[node_id]
            incoming = self.incoming(pn, out, outer)
            out[node_id] = self.node(pn, incoming, (*path, node_id), out)
        return out

    def incoming(self, pn: PlanNode, out: Mapping[str, Taint], outer: Taint) -> Taint:
        spec = pn.spec
        data = spec.model_dump(exclude={"node", "nodes", "edges", "agent"})
        parts: list[Taint] = []
        for ref in _refs(data):
            if ref.root == "inputs":
                parts.append(self.input_taint(ref.path[0] if ref.path else None))
            elif ref.root in {"item", "loop"}:
                parts.append(outer)
            elif ref.root in self.input_nodes:  # an input node returns the flow inputs
                parts.append(self.input_taint(ref.path[0] if ref.path else None))
            elif ref.root in out:
                parts.append(out[ref.root])
        if isinstance(spec, MergeNode):
            parts.extend(out[p] for p in pn.preds if p in out)
        return _merge(*parts)

    def node(  # noqa: PLR0911, PLR0912 - one branch per node kind reads best
        self,
        pn: PlanNode,
        incoming: Taint,
        path: tuple[str | int, ...],
        scope: Mapping[str, Taint],
    ) -> Taint:
        spec = pn.spec
        if isinstance(spec, AgentNode | RouterNode | LlmNode):
            # Read by the runtime: the model gets this node's input inside <untrusted> tags.
            pn.untrusted_input = UNTRUSTED in incoming or STEERED in incoming
        if isinstance(spec, AgentNode) and pn.agent is not None:
            return self.agent(pn.id, [pn.agent], incoming, path)
        if isinstance(spec, RouterNode):
            return self.agent(pn.id, list(pn.agents.values()), incoming, path)
        if isinstance(spec, LlmNode):
            return self.model_output(pn.id, incoming)
        if isinstance(spec, ToolNode):
            return self.tool(pn.id, spec, incoming, path)
        if isinstance(spec, HttpNode):
            return self.http(pn.id, spec, incoming, path)
        if isinstance(spec, InputNode):
            return self.input_taint(None)
        if isinstance(spec, HumanApprovalNode):
            if spec.on_reject != "stop":  # a rejected value still flows on
                return incoming
            return {k: v for k, v in incoming.items() if k != STEERED}
        if isinstance(spec, MapNode) and pn.body is not None:
            inner = self.body(pn.body, (*path, "node"), incoming, scope)
            return _merge(incoming, *inner)
        if isinstance(spec, LoopNode) and pn.body is not None:
            outer = incoming
            rounds: list[Taint] = []
            for _ in range(3):  # $loop.last feeds a round's output into the next round
                rounds = self.body(pn.body, (*path, "nodes"), outer, scope)
                widened = _merge(outer, *rounds)
                if widened == outer:
                    break
                outer = widened
            return _merge(outer, *rounds)
        return incoming

    def body(
        self, plan: Plan, path: tuple[str | int, ...], outer: Taint, scope: Mapping[str, Taint]
    ) -> list[Taint]:
        """Taints of a loop or map body's nodes; the body may also read outer nodes."""
        seen = self.plan(plan, path, outer, dict(scope))
        return [seen[node_id] for node_id in plan.order]

    def model_output(self, node: str, incoming: Taint) -> Taint:
        if UNTRUSTED in incoming or STEERED in incoming:
            return _merge(incoming, {STEERED: {f"node '{node}'"}})
        return incoming

    def agent(
        self, node: str, agents: list[AgentBody], incoming: Taint, path: tuple[str | int, ...]
    ) -> Taint:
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
        result = _merge(
            incoming,
            {UNTRUSTED: caps.untrusted, PRIVATE: caps.private},
        )
        return self.model_output(node, result)

    def sink(
        self, node: str, kind: str, incoming: Taint, extra_private: set[str], path: Any
    ) -> None:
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
        caps = self.tool_caps([spec.tool])
        if caps.outbound:
            private = incoming.get(PRIVATE, frozenset()) | caps.private
            untrusted = incoming.get(UNTRUSTED, frozenset())
            if STEERED in incoming or not (private and untrusted):
                self.sink(node, "Tool node", incoming, set(caps.private), path)
            else:
                # No model between them, but a tool argument (an address, a recipient) may
                # come straight from untrusted text and choose where the private data goes.
                self.findings.append(
                    Finding(
                        node,
                        path,
                        f"Tool node '{node}' sends private data ({_names(private)}) out "
                        f"together with untrusted content ({_names(untrusted)}), which may "
                        "decide where the data goes.",
                        f"Add a human_approval node before '{node}', or keep untrusted content "
                        "out of this tool's input. If the risk is understood, set "
                        "accept_risk: {trifecta: <why>} on the flow.",
                    )
                )
        return _merge(incoming, {UNTRUSTED: caps.untrusted, PRIVATE: caps.private})

    def http(self, node: str, spec: HttpNode, incoming: Taint, path: Any) -> Taint:
        self.sink(node, "HTTP node", incoming, set(), path)
        response: dict[str, set[str]] = {UNTRUSTED: {f"http node '{node}' response"}}
        if spec.auth is not None:
            response[PRIVATE] = {f"http node '{node}' (authenticated)"}
        return _merge(incoming, response)


def agent_trifecta(
    agent: AgentBody, project: Project, library: Mapping[str, AgentSpec]
) -> Finding | None:
    """For an agent run on its own: whether it holds all three legs by itself."""
    checker = _Checker({}, project, library)
    checker.agent(agent.name, [agent], {}, ())
    return checker.findings[0] if checker.findings else None


def find_trifecta(
    plan: Plan,
    inputs: Mapping[str, FieldSpec],
    project: Project,
    library: Mapping[str, AgentSpec],
) -> list[Finding]:
    """Every place in a compiled flow where the three legs meet.

    Also marks each model node whose input is untrusted (``PlanNode.untrusted_input``).
    """
    checker = _Checker(inputs, project, library)
    checker.plan(plan, ("nodes",), {})
    unique: dict[tuple[str | int, ...], Finding] = {}
    for finding in checker.findings:  # a loop body is checked once per round: keep the widest
        unique[finding.path] = finding
    return list(unique.values())


__all__ = ["Finding", "agent_trifecta", "find_trifecta"]
