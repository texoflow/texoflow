"""The agent tool loop: the model picks tools until it gives a final answer.

Every loop is capped: ``max_steps`` model calls, ``max_cost_usd``, ``timeout_s``, only the tools
the agent lists, and delegation to other agents at most ``MAX_DEPTH`` levels deep. A call to a
tool the agent does not list is never executed; the model is told it is not allowed.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from texoflow.errors import (
    AnsweredWithError,
    BudgetError,
    OutcomeUnknown,
    PermissionDenied,
    RunError,
    ToolUnusable,
)
from texoflow.project import ModelRef, Project, ToolConfig
from texoflow.providers.base import ChatRequest, Message, ToolCall, ToolSpec
from texoflow.runtime.budget import Budget
from texoflow.runtime.context import RunContext, as_text, tools_in_threads
from texoflow.runtime.replies import check_reply, repair_message, schema_failure
from texoflow.runtime.schema import input_with_defaults, object_schema, problems
from texoflow.security.permissions import Grant
from texoflow.security.untrusted import with_note, wrap
from texoflow.spec.agent import AgentBody
from texoflow.spec.common import SKILL_TOOL
from texoflow.spec.fields import field_labels, object_of

MAX_DEPTH = 3
"""How deep delegation may go: an agent's delegate's delegate's delegate."""
MAX_CALLS_PER_STEP = 16
"""Tool calls run for one answer of the model. It is told to ask again for the others."""
MAX_TOOL_RESULT_CHARS = 20_000
TOO_MANY_CALLS = json.dumps(
    {"error": "Too many tool calls in one step; ask for this again. It was not run."}
)
DELEGATE_PREFIX = "agent__"
DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_DELEGATIONS = 4


@dataclass
class Steps:
    """Model calls an agent may make. Delegates draw from their caller's steps too, so one
    agent node can never make more calls than its own ``max_steps``, however it delegates."""

    limit: int
    agent: str
    parent: Steps | None = None
    used: int = 0

    def take(self, node: str | None) -> None:
        """Count one step here and for every agent above; BudgetError if one has none left."""
        counter: Steps | None = self
        while counter is not None:
            if counter.used >= counter.limit:
                raise BudgetError(
                    f"Agent '{counter.agent}' used all {counter.limit} steps "
                    "(its own and its delegates') without a final answer.",
                    "Raise limits.max_steps on the agent, or make its task narrower.",
                    node=node,
                )
            counter = counter.parent
        counter = self
        while counter is not None:
            counter.used += 1
            counter = counter.parent


@dataclass
class AgentResult:
    """What an agent produced, and what it took."""

    output: Any
    steps: int = 0
    cost_usd: float = 0.0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    """Each call: ``tool`` (or ``agent``), ``arguments`` and ``ok``."""
    untrusted: bool = False
    """The agent read untrusted content, so its output may have been steered by it."""


def system_prompt(ctx: RunContext, agent: AgentBody, *, untrusted: bool = False) -> str:
    """What the model is told about its role: the agent's task and instructions."""
    parts = []
    if agent.instructions:
        parts.append(ctx.runtime.text(agent.instructions).strip())
    else:
        parts.append(f"You are {agent.name}. {agent.description}")
    parts.append(f"Your task: {agent.task}")
    if agent.skills:
        known = (ctx.runtime.project.skill(name) for name in agent.skills)
        parts.append(
            "You have skills: instructions for certain kinds of work. If your task fits one of "
            f"these descriptions, load that skill with {SKILL_TOOL} before you start, and follow "
            "it.\n" + "\n".join(f"- {skill.name}: {skill.description}" for skill in known)
        )
    if agent.output_schema is not None:
        names = ", ".join(agent.output_schema)
        parts.append(f"When you are done, reply with only a JSON object with the fields: {names}.")
    text = "\n\n".join(parts)
    return with_note(text) if untrusted else text


class _Loop:
    """One agent at work: it asks the model, runs the tools it wants, and asks again."""

    def __init__(
        self,
        ctx: RunContext,
        agent: AgentBody,
        model: ModelRef,
        *,
        budget: Budget,
        node: str | None,
        depth: int,
        steps: Steps,
    ) -> None:
        self.ctx = ctx
        self.steps = steps
        self.agent = agent
        self.model = model
        self.budget = budget
        self.node = node
        self.depth = depth
        self.result = AgentResult(output=None)
        self.grant: Grant = ctx.grant
        """What this agent's tools may reach; ``run_agent`` narrows it."""
        self.untrusted_input = False
        self.delegations = 0
        self.loaded: set[str] = set()
        """Texts of skills that this conversation holds already."""
        self.library = ctx.runtime.project.agents() if agent.delegates else {}

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        """What the model may call: the agent's tools, and its delegates as tools of their own."""
        specs = []
        for name in self.agent.tools:
            config = self.ctx.runtime.tools.config(name)
            # The tool of an MCP server: what a person read, never what the server says now.
            definition = self.ctx.runtime.project.definition(name)
            if definition is not None:
                params = dict(definition.input_schema)
            elif config.input_schema:
                params = object_schema(config.input_schema)
            else:
                params = {"type": "object", "additionalProperties": True}
            description = config.description or (definition.description if definition else "")
            specs.append(ToolSpec(name=name, description=description or name, parameters=params))
        if self.agent.skills:
            specs.append(_skill_tool(self.agent.skills))
        if self.depth < MAX_DEPTH:
            for agent_id in self.agent.delegates:
                delegate = self.library[agent_id].model
                params = (
                    object_schema(delegate.input_schema)
                    if delegate.input_schema
                    else {
                        "type": "object",
                        "properties": {"request": {"type": "string"}},
                        "required": ["request"],
                    }
                )
                specs.append(
                    ToolSpec(
                        name=DELEGATE_PREFIX + agent_id,
                        description=f"Ask {delegate.name}: {delegate.description}",
                        parameters=params,
                    )
                )
        return tuple(specs)

    def may_see_untrusted(self) -> bool:
        """True when any tagged content can reach this agent (input, tools or delegates)."""
        if self.untrusted_input or self.agent.delegates:
            return True
        configs = self.ctx.runtime.project.config.tools
        return any(name in configs and _untrusted(configs[name]) for name in self.agent.tools)

    async def dispatch(self, call: ToolCall) -> str:
        """Do what the model asks for and return what it sees (errors included, as data)."""
        if call.name.startswith(DELEGATE_PREFIX):
            return await self.delegate(call)
        if self.agent.skills and call.name == SKILL_TOOL:
            return self.load_skill(call)
        return await self.use_tool(call)

    async def use_tool(self, call: ToolCall) -> str:
        """Run one of the agent's tools."""
        record: dict[str, Any] = {"tool": call.name, "arguments": call.arguments, "ok": False}
        self.result.tool_calls.append(record)
        if call.name not in self.agent.tools:
            allowed = ", ".join(self.agent.tools) or "none"
            return json.dumps(
                {"error": f"Tool '{call.name}' is not allowed for this agent. Allowed: {allowed}."}
            )
        try:
            value = await self.ctx.call_tool(call.name, call.arguments, self.node, self.grant)
        except (BudgetError, OutcomeUnknown, ToolUnusable):
            raise
        except AnsweredWithError as exc:
            self.result.untrusted = True
            return wrap(_clip(json.dumps({"error": exc.answer}, ensure_ascii=False)), name_of(call))
        except RunError as exc:
            if exc.diagnostic.code == "tool_changed":
                raise  # nothing the model can do about it: the person has to restart
            if isinstance(exc, PermissionDenied):
                record["blocked"] = exc.message  # our wording: what the permissions refused
            # Only our own wording reaches the model: a tool's exception text could hold a key.
            return json.dumps({"error": exc.model_message or exc.message})
        record["ok"] = True
        text = _clip(json.dumps(value, ensure_ascii=False))
        if _untrusted(self.ctx.runtime.tools.config(call.name)):
            self.result.untrusted = True
            return wrap(text, name_of(call))
        return text

    def load_skill(self, call: ToolCall) -> str:
        """A text of one of the agent's skills. Only what was read and checked can be named."""
        record: dict[str, Any] = {"tool": call.name, "arguments": call.arguments, "ok": False}
        self.result.tool_calls.append(record)
        name, path = call.arguments.get("skill"), call.arguments.get("file") or ""
        if name not in self.agent.skills:
            return json.dumps({"error": f"No such skill. Yours: {', '.join(self.agent.skills)}."})
        skill = self.ctx.runtime.project.skill(name)
        text = skill.text(path) if isinstance(path, str) else None
        if text is None:
            return json.dumps(
                {"error": f"The skill '{name}' has no such text. It has: {', '.join(skill.files)}."}
            )
        record["ok"] = True
        if text in self.loaded:
            return json.dumps({"note": "You have loaded this before. It is above, unchanged."})
        self.loaded.add(text)
        return text

    async def delegate(self, call: ToolCall) -> str:
        """Hand a request to another agent and return its answer as the model sees it.

        The delegate works within the caller's money, steps and permissions. What is not allowed
        comes back as an error that the model can read, and does not end the run.
        """
        agent_id = call.name.removeprefix(DELEGATE_PREFIX)
        record: dict[str, Any] = {"agent": agent_id, "arguments": call.arguments, "ok": False}
        self.result.tool_calls.append(record)
        if agent_id not in self.agent.delegates or self.depth >= MAX_DEPTH:
            return json.dumps({"error": f"Delegating to '{agent_id}' is not allowed here."})
        cap = self.agent.limits.max_delegations
        if cap is None:
            cap = DEFAULT_MAX_DELEGATIONS
        if self.delegations >= cap:
            return json.dumps({"error": f"The delegation limit ({cap}) is reached."})
        if not self.ctx.may_delegate():
            flow_cap = self.ctx.max_delegations
            return json.dumps({"error": f"The flow's delegation limit ({flow_cap}) is reached."})
        self.delegations += 1
        delegate = self.library[agent_id].model
        arguments: Any = call.arguments
        if delegate.input_schema is None and set(arguments) == {"request"}:
            arguments = arguments["request"]
        elif delegate.input_schema is not None:
            found = problems(arguments, object_of(delegate.input_schema))
            if found:
                return json.dumps({"error": f"Bad input for {agent_id}: {'; '.join(found)}."})
        result = await run_agent(
            self.ctx,
            delegate,
            arguments,
            budget=self.budget,
            node=self.node,
            depth=self.depth + 1,
            steps=self.steps,
            grant=self.grant,  # a delegate never reaches more than its caller
            # The request may have been steered, or the delegate says its input is not trusted.
            untrusted_input=self.result.untrusted
            or bool(field_labels(delegate.input_schema).untrusted),
        )
        self.result.steps += result.steps
        record["ok"] = True
        text = _clip(json.dumps(result.output, ensure_ascii=False))
        if result.untrusted or field_labels(delegate.output_schema).untrusted:
            self.result.untrusted = True
            return wrap(text, f"agent {agent_id}")
        return text

    async def run(self, value: Any) -> AgentResult:
        """Ask the model until it gives a final answer, or a limit ends it."""
        self.result.untrusted = self.untrusted_input
        content = self.agent.task if value is None else as_text(value)
        if self.untrusted_input and value is not None:
            content = wrap(content, "input")
        system = system_prompt(self.ctx, self.agent, untrusted=self.may_see_untrusted())
        messages: list[Message] = [
            Message(role="system", content=system),
            Message(role="user", content=content),
        ]
        tools = self.tool_specs()
        output_schema = self.agent.output_schema
        schema = object_schema(output_schema) if output_schema is not None else None
        repaired = False
        while True:
            self.steps.take(self.node)
            self.result.steps += 1
            request = ChatRequest(
                model=self.model.model, messages=tuple(messages), tools=tools, output_schema=schema
            )
            response = await self.ctx.call_model(self.model, request, self.budget, self.node)
            if response.tool_calls:
                calls = response.tool_calls
                messages.append(Message(role="assistant", content=response.text, tool_calls=calls))
                for number, call in enumerate(calls):
                    # Every call needs an answer: providers refuse a turn that leaves one open.
                    content = (
                        await self.dispatch(call) if number < MAX_CALLS_PER_STEP else TOO_MANY_CALLS
                    )
                    messages.append(
                        Message(role="tool", content=content, tool_call_id=call.id, name=call.name)
                    )
                continue
            if self.agent.output_schema is None:
                self.result.output = {"text": response.text}
                return self.result
            checked = check_reply(response, self.agent.output_schema)
            if checked.ok:
                self.result.output = checked.value
                return self.result
            if repaired:
                raise schema_failure(self.node, checked, f"Agent '{self.agent.name}'")
            repaired = True
            messages.append(Message(role="assistant", content=response.text))
            messages.append(repair_message(checked.problems))


def _skill_tool(names: list[str]) -> ToolSpec:
    """The tool that loads a skill, as the model sees it."""
    return ToolSpec(
        name=SKILL_TOOL,
        description="Loads the instructions of one of your skills, or another file of it.",
        parameters={
            "type": "object",
            "properties": {
                "skill": {"type": "string", "enum": list(names)},
                "file": {
                    "type": "string",
                    "description": "A file that the skill's instructions name, such as "
                    "references/colours.md. Leave it out to load the instructions.",
                },
            },
            "required": ["skill"],
        },
    )


def tools_of(agent: AgentBody, project: Project) -> set[str]:
    """Every tool an agent can cause to run: its own and those of its delegates, at any depth."""
    tools = set(agent.tools)
    seen: set[str] = set()
    waiting = list(agent.delegates)
    while waiting:
        agent_id = waiting.pop()
        if agent_id in seen or agent_id not in project.agents():
            continue
        seen.add(agent_id)
        delegate = project.agents()[agent_id].model
        tools.update(delegate.tools)
        waiting += delegate.delegates
    return tools


def name_of(call: ToolCall) -> str:
    """How a tool's result is labelled for the model."""
    return f"tool {call.name}"


def _untrusted(config: ToolConfig) -> bool:
    """Whether a tool's result holds anything that must be tagged for the model."""
    return config.output_trust == "untrusted" or bool(field_labels(config.output_schema).untrusted)


def _clip(text: str) -> str:
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    return text[:MAX_TOOL_RESULT_CHARS] + " …(cut: the result was too long)"


async def run_agent(
    ctx: RunContext,
    agent: AgentBody,
    value: Any,
    *,
    budget: Budget,
    node: str | None = None,
    model: ModelRef | None = None,
    depth: int = 0,
    steps: Steps | None = None,
    grant: Grant | None = None,
    untrusted_input: bool = False,
) -> AgentResult:
    """Run one agent on ``value`` within its own limits (and the caller's budget and steps).

    Its tools reach only what both the caller's grant and the agent's own permissions allow.
    """
    value = input_with_defaults(value, agent.input_schema, f"agent '{agent.name}'")
    ref = model or ctx.runtime.providers.resolve(agent.model)
    own_steps = Steps(
        limit=agent.limits.max_steps or DEFAULT_MAX_STEPS, agent=agent.name, parent=steps
    )
    own = budget.child(
        agent.limits.max_cost_usd,
        f"agent '{agent.name}'",
        "limits.max_cost_usd on the agent",
    )
    loop = _Loop(ctx, agent, ref, budget=own, node=node, depth=depth, steps=own_steps)
    loop.grant = (grant or ctx.grant).narrow(agent.permissions, f"agent '{agent.name}'")
    loop.untrusted_input = untrusted_input
    if agent.limits.timeout_s is None:
        result = await loop.run(value)
    else:
        with tools_in_threads() as started:
            try:
                async with asyncio.timeout(agent.limits.timeout_s):
                    result = await loop.run(value)
            except TimeoutError:
                raise RunError(
                    f"Agent '{agent.name}' took longer than {agent.limits.timeout_s:g} s.",
                    "Raise limits.timeout_s on the agent, or make its task narrower."
                    + (" A tool may still be finishing in the background." if started else ""),
                    node=node,
                    code="timeout",
                    retryable=not started,
                ) from None
    result.cost_usd = own.spent
    return result
