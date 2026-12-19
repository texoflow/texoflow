"""The public ``Agent``: define once, run alone, or drop into any workflow.

::

    from texoflow import Agent

    researcher = Agent.load("agents/researcher.agent.yaml")
    result = researcher.run(question="What changed in India's DPDP Rules?")

    reviewer = Agent(name="Reviewer", description="Checks drafts for factual errors.",
                     task="List each unsupported claim.", model="smart")
    reviewer.save("agents/reviewer.agent.yaml")
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from texoflow.agents.loop import AgentResult, run_agent
from texoflow.errors import RunError
from texoflow.project import CONFIG_NAME, Project
from texoflow.providers.base import Provider
from texoflow.runtime.budget import Budget, tightest
from texoflow.runtime.context import Providers, RunContext, Runtime, ToolFunction, Tools
from texoflow.security.redact import redact_value
from texoflow.security.secrets import Secrets, SecretSource, source_from
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.yamlio import AGENT_SUFFIX, Document, load_agent, new_document, validate


def _project_for(start: Path) -> Project:
    """The project around ``start``, or an empty one when there is no texo.toml."""
    folder = start if start.is_dir() else start.parent
    for candidate in (folder, *folder.parents):
        if (candidate / CONFIG_NAME).is_file():
            return Project.load(candidate)
    return Project(root=folder)


class Agent:
    """A named, reusable worker: description, task, model, tools and limits."""

    def __init__(
        self,
        name: str,
        description: str,
        task: str,
        model: str,
        *,
        instructions: str | None = None,
        tools: list[str] | None = None,
        delegates: list[str] | None = None,
        input_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        limits: Mapping[str, Any] | None = None,
        color: str = "indigo",
        project: Project | None = None,
        provider: Provider | None = None,
        providers: Mapping[str, Provider] | None = None,
        tool_functions: Mapping[str, ToolFunction] | None = None,
        secrets: Mapping[str, str] | SecretSource | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "name": name,
            "description": description,
            "task": task,
            "model": model,
            "instructions": instructions,
            "tools": list(tools or []),
            "delegates": list(delegates or []),
            "input_schema": dict(input_schema) if input_schema is not None else None,
            "output_schema": dict(output_schema) if output_schema is not None else None,
            "color": color,
        }
        if limits is not None:
            data["limits"] = dict(limits)
        self.body: AgentBody = validate(AgentBody, {k: v for k, v in data.items() if v is not None})
        self.project = project
        self.provider = provider
        self.providers = providers
        self.tool_functions = tool_functions
        self.secrets = secrets
        self._doc: Document[AgentSpec] | None = None

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        project: Project | None = None,
        provider: Provider | None = None,
        providers: Mapping[str, Provider] | None = None,
        tools: Mapping[str, ToolFunction] | None = None,
        secrets: Mapping[str, str] | SecretSource | None = None,
    ) -> Agent:
        """Load an ``*.agent.yaml`` file (its project is found from the file's folder)."""
        file = Path(path)
        doc = load_agent(file)
        spec = doc.model
        agent = cls.__new__(cls)
        agent.body = AgentBody.model_validate(spec.model_dump(exclude={"version", "id"}))
        agent.project = project or _project_for(file.resolve())
        agent.provider = provider
        agent.providers = providers
        agent.tool_functions = tools
        agent.secrets = secrets
        agent._doc = doc
        return agent

    @property
    def name(self) -> str:
        return self.body.name

    def __repr__(self) -> str:
        return f"Agent(name={self.body.name!r}, model={self.body.model!r})"

    def save(self, path: str | Path | None = None) -> Path:
        """Save as ``agents/<id>.agent.yaml``; comments in an existing file are kept."""
        if path is None:
            if self._doc is None:
                raise RunError(
                    "This agent has no file yet.",
                    "Pass a path, e.g. agent.save('agents/reviewer.agent.yaml').",
                    code="no_path",
                )
            target = self._doc.path
        else:
            target = Path(path)
        if not target.name.endswith(AGENT_SUFFIX):
            raise RunError(
                f"Agent files must end in {AGENT_SUFFIX}: '{target.name}'.",
                f"Use a name like agents/{target.stem.split('.')[0]}{AGENT_SUFFIX}.",
                code="bad_path",
            )
        agent_id = target.name.removesuffix(AGENT_SUFFIX)
        spec = AgentSpec.model_validate(
            {"version": 1, "id": agent_id, **self.body.model_dump(exclude_unset=True)}
        )
        if self._doc is not None and self._doc.path.resolve() == target.resolve():
            self._doc.model = spec
        else:
            self._doc = new_document(spec, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._doc.save(target)
        return target

    def run(self, input: Any = None, /, **fields: Any) -> AgentResult:  # noqa: A002 - reads well
        """Run the agent once: ``run("text")`` or ``run(question="...")``."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(input, **fields))
        raise RunError(
            "Agent.run() cannot be called from async code.",
            "Use 'await agent.arun(...)' instead.",
            code="in_event_loop",
        )

    async def arun(self, input: Any = None, /, **fields: Any) -> AgentResult:  # noqa: A002
        """The async form of ``run()``."""
        if input is not None and fields:
            raise RunError(
                "Pass the input either as one value or as keywords, not both.",
                "Use agent.run('text') or agent.run(field=value).",
                code="bad_input",
            )
        value = fields if fields else input
        project = self.project or _project_for(Path.cwd())
        source = source_from(self.secrets, project.root)
        runtime = Runtime(
            project=project,
            providers=Providers(project, self.provider, self.providers, secret_source=source),
            tools=Tools(project, self.tool_functions),
            secret_source=source,
        )
        limit = tightest(project.config.limits.max_cost_usd_per_run)
        ctx = RunContext(
            runtime=runtime,
            run_id=uuid.uuid4().hex,
            budget=Budget(max_cost_usd=limit, label=f"agent '{self.name}'"),
            secrets=Secrets(runtime.secret_source, frozenset(self.body.permissions.secrets)),
            network=tuple(self.body.permissions.network),
        )
        for tool in self.body.tools:
            runtime.tools.config(tool)  # unknown tools fail before any model call
        result = await run_agent(ctx, self.body, value, budget=ctx.budget)
        # Like RunResult: what leaves the runtime has secret values masked.
        result.output = redact_value(result.output)
        result.tool_calls = redact_value(result.tool_calls)
        return result
