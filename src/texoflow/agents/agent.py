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
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from texoflow.agents.loop import AgentResult, run_agent, tools_of
from texoflow.errors import RunError
from texoflow.project import CONFIG_NAME, Project
from texoflow.providers.base import Provider
from texoflow.runtime.budget import Budget, daily, day_start
from texoflow.runtime.context import (
    Providers,
    RunContext,
    Runtime,
    ToolFunction,
    Tools,
    in_event_loop,
)
from texoflow.runtime.schema import input_with_defaults, problems, with_defaults
from texoflow.runtime.values import ensure_json
from texoflow.security.permissions import Grant
from texoflow.security.redact import redact_value, written_key
from texoflow.security.secrets import Secrets, SecretSource, source_from
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import check_identifier
from texoflow.spec.fields import FieldSpec, field_labels, object_of
from texoflow.spec.yamlio import AGENT_SUFFIX, Document, load_agent, new_document, validate

if TYPE_CHECKING:
    from texoflow.runtime.checkpoints import SqliteStore


def _project_for(start: Path) -> Project:
    """The project around ``start``, or an empty one when there is no texo.toml."""
    folder = start if start.is_dir() else start.parent
    for candidate in (folder, *folder.parents):
        if (candidate / CONFIG_NAME).is_file():
            return Project.load(candidate)
    return Project(root=folder)


class Agent:
    """A named, reusable worker: description, task, model, tools and limits."""

    _record: Path | None = None
    """Where ``texo agents try --record`` saves the model's answers."""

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
        skills: list[str] | None = None,
        input_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        limits: Mapping[str, Any] | None = None,
        permissions: Mapping[str, Any] | None = None,
        color: str = "indigo",
        icon: str | None = None,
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
            "skills": list(skills or []),
            "input_schema": dict(input_schema) if input_schema is not None else None,
            "output_schema": dict(output_schema) if output_schema is not None else None,
            "color": color,
            "icon": icon,
        }
        if limits is not None:
            data["limits"] = dict(limits)
        if permissions is not None:
            data["permissions"] = dict(permissions)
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
        agent.body = AgentBody.model_validate(
            # Only what the file says: save() must not write out every default.
            spec.model_dump(exclude={"version", "id"}, exclude_unset=True)
        )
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
        """Save as ``agents/<id>.agent.yaml``.

        A file that is there already gets this agent's settings in place of its own; its comments
        stay.
        """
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
        try:
            check_identifier(agent_id, "agent id")
        except ValueError as exc:
            raise RunError(str(exc), "Rename the file.", code="bad_path") from None
        spec = AgentSpec.model_validate(
            {"version": 1, "id": agent_id, **self.body.model_dump(exclude_unset=True)}
        )
        if self._doc is not None and self._doc.path.resolve() == target.resolve():
            self._doc.model = spec
        elif target.exists():
            self._doc = load_agent(target)
            self._doc.model = spec
        else:
            self._doc = new_document(spec, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._doc.save(target)
        return target

    def _check_trifecta(self, project: Project) -> None:
        """Refuse an agent that reads untrusted text, has private data and can send data out."""
        from texoflow.security.trifecta import agent_trifecta  # noqa: PLC0415 - avoids a cycle

        library = {k: d.model for k, d in project.agents().items()} if self.body.delegates else {}
        finding = agent_trifecta(self.body, project, library)
        if finding is not None:
            raise RunError(
                finding.message,
                "Remove one of the three, or run the agent in a flow where a human_approval "
                "node sits between reading and sending (a flow can also accept the risk).",
                code="trifecta",
            )

    def _check_keys(self, runtime: Runtime) -> None:
        """Refuse a key written into the agent or its instructions, as a flow does."""
        text = runtime.text(self.body.instructions) if self.body.instructions else ""
        key = written_key([self.body.model_dump(), text])
        if key is not None:
            raise RunError(
                f"The agent '{self.name}' holds what looks like {key}.",
                "Take it out and replace it at its provider. Store the new one with: texo secrets "
                "set <name>, and name it in texo.toml.",
                code="key_in_file",
            )

    def run(self, input: Any = None, /, **fields: Any) -> AgentResult:  # noqa: A002 - reads well
        """Run the agent once: ``run("text")`` or ``run(question="...")``."""
        if not in_event_loop():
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
        if self.body.input_schema is not None and isinstance(value, Mapping):
            value = _checked_input(self.name, self.body.input_schema, value)
        project = self.project or _project_for(Path.cwd())
        source = source_from(self.secrets, project.root)
        runtime = Runtime(
            project=project,
            providers=Providers(
                project, self.provider, self.providers, secret_source=source, record=self._record
            ),
            tools=Tools(project, self.tool_functions),
            secret_source=source,
        )
        for tool in self.body.tools:
            runtime.tools.config(tool)  # unknown tools fail before any model call
        for skill in self.body.skills:
            project.skill(skill)  # and so does a skill that is missing or broken
        self._check_trifecta(project)
        self._check_keys(runtime)
        run_id = uuid.uuid4().hex
        per_day = project.config.limits.max_cost_usd_per_day
        store = _ledger(project, run_id, self.name) if per_day is not None else None
        budget = Budget(
            max_cost_usd=project.config.limits.max_cost_usd_per_run,
            label=f"agent '{self.name}'",
            where="limits.max_cost_usd_per_run in texo.toml",
            parent=daily(per_day, _spent_today(store, run_id)),
        )
        ctx = RunContext(
            runtime=runtime,
            run_id=run_id,
            budget=budget,
            secrets=Secrets(runtime.secret_source, frozenset(self.body.permissions.secrets)),
            grant=Grant(()),  # no flow around it: run_agent adds the agent's own permissions
            on_spend=(lambda: store.save_spend(run_id, budget.spent)) if store else None,
        )
        try:
            ctx.check_servers(tools_of(self.body, project))
            async with runtime.providers.session():
                result = await run_agent(
                    ctx,
                    self.body,
                    value,
                    budget=ctx.budget,
                    # No flow says where the input comes from: the agent's own labels do.
                    untrusted_input=bool(field_labels(self.body.input_schema).untrusted),
                )
        finally:
            await ctx.close()
            if store is not None:
                store.save_spend(run_id, budget.spent)
        # Like RunResult: what leaves the runtime has secret values masked.
        result.output = redact_value(result.output)
        result.tool_calls = redact_value(result.tool_calls)
        return result


def _checked_input(
    name: str, fields: Mapping[str, FieldSpec], value: Mapping[str, Any]
) -> dict[str, Any]:
    """The agent's input, checked against its input_schema, with defaults filled in."""
    expected = object_of(dict(fields))
    plain = ensure_json(value, f"The input of agent '{name}'")
    found = problems(plain, expected)
    if found:
        raise RunError(
            f"The input of agent '{name}' does not match its input_schema: {'; '.join(found)}.",
            f"Pass the fields it declares: {', '.join(fields)}.",
            code="bad_input",
        )
    filled = input_with_defaults(plain, fields, f"agent '{name}'")
    checked: dict[str, Any] = with_defaults(filled, expected)
    return checked


def _ledger(project: Project, run_id: str, name: str) -> SqliteStore:
    """The project's run store, with this agent run in it, so the daily limit sees its spend.

    Only the spend is kept (no inputs or outputs): an agent alone keeps no run history.
    """
    from texoflow.runtime.checkpoints import (  # noqa: PLC0415
        DB_NAME,
        SPENDING,
        RunRecord,
        SqliteStore,
    )

    store = SqliteStore(project.root / ".texo" / DB_NAME)
    now = time.time()
    store.start(
        RunRecord(run_id, f"agent:{name}", SPENDING, "completed", {}, started=now, updated=now)
    )
    return store


def _spent_today(store: SqliteStore | None, run_id: str) -> Callable[[], float]:
    """What other runs of the project (flows and agents) spent today."""

    def spent() -> float:
        return store.spent_since(day_start(), exclude=run_id) if store is not None else 0.0

    return spent
