"""What an exported file cannot do: reasons not to write it, and what it leaves out.

Everything is said before a file is written. A reason to stop means that the file would do
something else than the workflow. A loss means that it does the same work without a protection or
a convenience of Texo Flow, which a person has to accept.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from texoflow.compile.plan import Plan, PlanNode
from texoflow.errors import Diagnostic
from texoflow.export.targets import TARGETS, Target
from texoflow.project import BUILTIN_TOOLS, ModelRef, ToolConfig
from texoflow.runtime.context import CONTEXT_PARAMETER
from texoflow.security.permissions import host_allowed
from texoflow.spec.agent import AgentBody
from texoflow.spec.nodes import HttpNode, HumanApprovalNode, ToolNode
from texoflow.workflow import Workflow


@dataclass(frozen=True)
class Loss:
    """Something Texo Flow does for a run and an exported file does not."""

    code: str
    title: str
    detail: str


def every_step(plan: Plan) -> Iterator[PlanNode]:
    """All steps, also those inside loops and maps."""
    for node in plan.nodes.values():
        yield node
        if node.body is not None:
            yield from every_step(node.body)


def every_agent(workflow: Workflow) -> Iterator[tuple[str, AgentBody]]:
    """All agents with the step they work for, also those that others hand work to."""
    library = workflow.project.agents()
    for node in every_step(workflow.plan):
        waiting = [*node.agents.values(), *([node.agent] if node.agent is not None else [])]
        seen: set[str] = set()
        while waiting:
            agent = waiting.pop()
            yield node.id, agent
            for key in agent.delegates:
                if key not in seen:
                    seen.add(key)
                    waiting.append(library[key].model)


def models_used(workflow: Workflow) -> Iterator[tuple[str, ModelRef, bool]]:
    """Every model with its step, and whether it only steps in when another one fails."""
    for node in every_step(workflow.plan):
        if node.model is not None:
            yield node.id, node.model, False
        if node.fallback is not None:
            yield node.id, node.fallback, True
    for step, agent in every_agent(workflow):
        yield step, workflow.runtime.providers.resolve(agent.model), False


def tools_used(workflow: Workflow) -> dict[str, ToolConfig]:
    names = [n.spec.tool for n in every_step(workflow.plan) if isinstance(n.spec, ToolNode)]
    names += [tool for _, agent in every_agent(workflow) for tool in agent.tools]
    config = workflow.project.config.tools
    return {name: config[name] for name in sorted(set(names))}


# ---------------------------------------------------------------- reasons to stop


def reasons_to_stop(workflow: Workflow, target: Target) -> list[Diagnostic]:
    """Why this workflow cannot be exported to this target, if it cannot."""
    found = [*_wrong_providers(workflow, target), *_tools_without_tool_models(workflow, target)]
    for name, tool in tools_used(workflow).items():
        if tool.function not in BUILTIN_TOOLS and _wants_texo(workflow, tool):
            found.append(
                _problem(
                    f"Tool '{name}' takes a '{CONTEXT_PARAMETER}' parameter, which only exists "
                    "inside Texo Flow.",
                    f"Give the file a function without it: one that makes its requests itself, "
                    f"registered as another tool. Texo Flow can go on using '{name}'.",
                    "export_tool",
                )
            )
    hosts = workflow.spec.permissions.network
    for node in every_step(workflow.plan):
        if isinstance(node.spec, HttpNode):
            host = (urlsplit(node.spec.url).hostname or "").lower()
            if not host_allowed(host, hosts):
                found.append(
                    _problem(
                        f"Step '{node.id}' may not reach {host}: it is not in the flow's "
                        "permissions.network.",
                        f"Add {host} to permissions.network if this is intended.",
                        "permission",
                        node.id,
                    )
                )
    return found


def _wrong_providers(workflow: Workflow, target: Target) -> list[Diagnostic]:
    """One file uses one SDK."""
    providers = workflow.project.config.providers
    wrong: dict[str, list[str]] = {}
    kinds: set[str] = set()
    for step, ref, spare in models_used(workflow):
        if spare:
            continue
        kind = providers[ref.provider].kind
        kinds.add(kind)
        if kind != target.kind:
            named = ref.alias or f"{ref.provider}:{ref.model}"
            wrong.setdefault(f"'{named}' ({ref.provider}:{ref.model})", []).append(step)
    if not wrong:
        return []
    models = "; ".join(
        f"{model} in {', '.join(dict.fromkeys(steps))}" for model, steps in wrong.items()
    )
    fitting = next((t.name for t in TARGETS.values() if kinds == {t.kind}), None)
    fix = (
        f"Use --to {fitting}."
        if fitting
        else f'Let these steps use a model of a provider with kind = "{target.kind}" in texo.toml.'
    )
    return [
        _problem(
            f"The {target.title} does not reach every model of this workflow: {models}.",
            fix,
            "export_provider",
        )
    ]


def _tools_without_tool_models(workflow: Workflow, target: Target) -> list[Diagnostic]:
    providers = workflow.project.config.providers
    found: dict[str, Diagnostic] = {}
    for step, agent in every_agent(workflow):
        ref = workflow.runtime.providers.resolve(agent.model)
        config = providers[ref.provider]
        if config.kind != target.kind or not (agent.tools or agent.delegates):
            continue
        fix = target.refuses_tools(ref, config)
        if fix:
            text = f"Agent '{agent.name}' has tools, which {ref.model} does not take here."
            found.setdefault(agent.name, _problem(text, fix, "export_tools", step))
    return list(found.values())


def _wants_texo(workflow: Workflow, tool: ToolConfig) -> bool:
    """Whether a function has a ``texo`` parameter. Its file is read, not run."""
    module, function = tool.function.split(":", 1)
    path = workflow.project.module_file(module)
    if path is None:
        return False
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError, RecursionError):
        return False
    return any(
        argument.arg == CONTEXT_PARAMETER
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == function
        for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
    )


def _problem(message: str, fix: str, code: str, node: str | None = None) -> Diagnostic:
    return Diagnostic(message=message, fix=fix, code=code, node=node)


# ---------------------------------------------------------------- losses


def losses(workflow: Workflow, target: Target) -> list[Loss]:
    """What this workflow has in Texo Flow and will not have as a file."""
    steps = list(every_step(workflow.plan))
    tools = tools_used(workflow)
    found = [
        Loss(
            "history",
            "Run history and going on after a stop",
            "Nothing is saved: a run that breaks off starts again from the beginning.",
        ),
        Loss(
            "risk_check",
            "The check for risky combinations",
            "Texo Flow refuses a workflow that mixes untrusted text, private data and a way out. "
            "Changes you make to the file are not checked.",
        ),
    ]
    if any(True for _ in models_used(workflow)):
        found.append(
            Loss(
                "limits",
                "Spending limits",
                "Costs are not counted. Set a limit in your provider's own settings.",
            )
        )
    limits = workflow.spec.limits
    counted = [
        name for name in ("max_steps", "max_delegations") if getattr(limits, name) is not None
    ]
    if counted:
        found.append(
            Loss(
                "run_limits",
                f"The workflow's {' and '.join(counted)}",
                "Each agent still has its own limits.",
            )
        )
    if any(isinstance(node.spec, HumanApprovalNode) for node in steps):
        found.append(
            Loss(
                "pause",
                "Approvals that wait",
                "The file asks in the terminal, or calls your own function, and waits for the "
                "answer. It cannot be answered later or in the Studio, and takes no note.",
            )
        )
    if any(isinstance(node.spec, HttpNode) for node in steps) or any(
        tool.function == "texoflow.tools:fetch_url" for tool in tools.values()
    ):
        found.append(
            Loss(
                "private_addresses",
                "The check for private addresses",
                "Only the names of hosts are checked, not whether a name leads into your own "
                "network.",
            )
        )
    if any(tool.function not in BUILTIN_TOOLS for tool in tools.values()):
        found.append(
            Loss(
                "tool_code",
                "The check of your tools' code",
                "Texo Flow notices when a tool's code changes during a run. The file runs what "
                "it finds.",
            )
        )
    if _keys_used(workflow, target):
        found.append(
            Loss(
                "secrets",
                "The keychain, and hiding keys in results",
                "Keys come from environment variables. A key that a server or tool sends back is "
                "not blacked out.",
            )
        )
    found += _spare_models(workflow, target)
    return found


def _keys_used(workflow: Workflow, target: Target) -> bool:
    """Whether the file sends a key anywhere."""
    providers = workflow.project.config.providers
    return any(
        provider.secret is not None and provider.kind == target.kind
        for provider in (providers[ref.provider] for _, ref, _ in models_used(workflow))
    ) or any(
        isinstance(node.spec, HttpNode) and node.spec.auth is not None
        for node in every_step(workflow.plan)
    )


def _spare_models(workflow: Workflow, target: Target) -> list[Loss]:
    providers = workflow.project.config.providers
    gone = [
        f"{ref.alias or ref.model} in '{step}'"
        for step, ref, spare in models_used(workflow)
        if spare and providers[ref.provider].kind != target.kind
    ]
    if not gone:
        return []
    return [
        Loss(
            "fallback",
            "Second models of other providers",
            f"One file uses one SDK, so these are left out: {', '.join(gone)}.",
        )
    ]


__all__ = [
    "Loss",
    "every_agent",
    "every_step",
    "losses",
    "models_used",
    "reasons_to_stop",
    "tools_used",
]
