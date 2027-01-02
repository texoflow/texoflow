"""What an exported file cannot do: reasons not to write it, and what it leaves out.

Everything is said before a file is written. A reason to stop means that the file would do
something else than the workflow. A loss means that it does the same work without a protection or
a convenience of Texo Flow, which a person has to accept.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from texoflow.compile.plan import Plan, PlanNode
from texoflow.errors import Diagnostic, RunError
from texoflow.export.targets import Target, target_for
from texoflow.export.tool_code import why_refused
from texoflow.project import BUILTIN_TOOLS, ModelRef, ToolConfig
from texoflow.security.net import check_url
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


def target_of(workflow: Workflow) -> Target:
    """The target that fits the workflow's models."""
    providers = workflow.project.config.providers
    return target_for(
        {providers[ref.provider].kind for _, ref, spare in models_used(workflow) if not spare}
    )


def tools_used(workflow: Workflow) -> dict[str, ToolConfig]:
    names = [n.spec.tool for n in every_step(workflow.plan) if isinstance(n.spec, ToolNode)]
    names += [tool for _, agent in every_agent(workflow) for tool in agent.tools]
    config = workflow.project.config.tools
    return {name: config[name] for name in sorted(set(names))}


# ---------------------------------------------------------------- reasons to stop


def reasons_to_stop(workflow: Workflow, target: Target) -> list[Diagnostic]:
    """Why this workflow cannot be exported to this target, if it cannot."""
    found = [*_wrong_providers(workflow, target), *_tools_without_tool_models(workflow, target)]
    for step, agent in every_agent(workflow):
        if agent.skills:
            found.append(
                _problem(
                    f"Agent '{agent.name}' has skills, which an exported file cannot load.",
                    "Run this workflow with Texo Flow, or put what the skills say into the agent's "
                    "instructions.",
                    "export_skills",
                    step,
                )
            )
    for name, tool in tools_used(workflow).items():
        if tool.mcp is not None:
            found.append(
                _problem(
                    f"Tool '{name}' belongs to the MCP server '{tool.server}', which an exported "
                    "file cannot use: nothing there would check the server before it starts.",
                    "Run this workflow with Texo Flow, or give the file a Python function of your "
                    "own instead of this tool.",
                    "export_mcp",
                )
            )
        elif tool.function not in BUILTIN_TOOLS:
            refused = why_refused(workflow.project, tool)
            if refused is not None:
                message = f"Tool '{name}' cannot be used in a file: {refused.reason}"
                found.append(_problem(message, refused.fix, "export_tool"))
    hosts = workflow.spec.permissions.network
    for node in every_step(workflow.plan):
        if isinstance(node.spec, HttpNode):
            try:
                has_key = node.spec.auth is not None
                url = check_url(node.spec.url, has_secret=has_key, node=node.id, what="http step")
            except RunError as error:
                found.append(error.diagnostic)
                continue
            host = url.host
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
    fitting = target_for(kinds)
    fix = (
        f"Export it for the {fitting.title} instead (in a terminal: --to {fitting.name})."
        if kinds == {fitting.kind}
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
    """Agents with tools whose model takes none through this SDK."""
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


def _problem(message: str, fix: str, code: str, node: str | None = None) -> Diagnostic:
    return Diagnostic(message=message, fix=fix, code=code, node=node)


# ---------------------------------------------------------------- losses


TEMPLATE_LIMITS = Loss(
    "template_limits",
    "Limits on templates",
    "A template that makes far too much text is not stopped.",
)
"""Only for files that need Jinja: most templates become plain Python."""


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
    if workflow.spec.accept_risk:
        accepted = [w.message for w in workflow.warnings if w.code in workflow.spec.accept_risk]
        found.append(
            Loss(
                "accepted_risk",
                "A risky combination that somebody accepted",
                " ".join(accepted) or "This workflow has an accept_risk: read why.",
            )
        )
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
    if any(tool.function == "texoflow.tools:write_file" for tool in tools.values()):
        found.append(
            Loss(
                "prompt_files",
                "The protection of prompt files",
                "Texo Flow keeps tools from writing files that a workflow uses as instructions. "
                "The file only keeps them from code and settings.",
            )
        )
    if _keys_used(workflow, target):
        found.append(
            Loss(
                "secrets",
                "The keychain, and hiding keys in results",
                "Keys come from environment variables. Texo Flow sends a key only to servers it "
                "was stored for, the file to those the workflow names. A key that a server or tool "
                "sends back is not blacked out.",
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
    """The second models that a file for one SDK cannot ask."""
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
    "TEMPLATE_LIMITS",
    "Loss",
    "every_agent",
    "every_step",
    "losses",
    "models_used",
    "reasons_to_stop",
    "target_of",
    "tools_used",
]
