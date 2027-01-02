"""The public API for workflows: ``load()``, ``Workflow`` and ``RunResult``.

::

    from texoflow import load

    flow = load("workflows/support_triage.flow.yaml")
    result = flow.run(ticket="I was charged twice this month")   # or: await flow.arun(...)
    if result.status == "paused":
        waiting = result.pending[0]  # look at waiting.value before answering
        result = flow.resume(result.run_id, approved=True, seal=waiting.seal)
    print(result.outputs["reply"], result.cost_usd, result.run_id)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Coroutine, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from texoflow.agents.loop import tools_of
from texoflow.compile import Plan, compile_document
from texoflow.errors import Diagnostic, RunError
from texoflow.project import Project
from texoflow.providers.base import Provider
from texoflow.runtime.budget import Budget, daily, day_start, tightest
from texoflow.runtime.checkpoints import (
    DB_NAME,
    STALE_AFTER_S,
    MemoryStore,
    NodeRecord,
    RunRecord,
    RunStatus,
    RunStore,
    SqliteStore,
    check_run_id,
)
from texoflow.runtime.context import (
    ApprovalRequest,
    ApproveCallback,
    Decision,
    EventCallback,
    Providers,
    RunContext,
    Runtime,
    ToolFunction,
    Tools,
    in_event_loop,
)
from texoflow.runtime.executor import Executor
from texoflow.runtime.schema import problems, with_defaults
from texoflow.runtime.values import Scope, ensure_json, resolve
from texoflow.security.net import Resolver
from texoflow.security.permissions import Grant
from texoflow.security.redact import redact, redact_value
from texoflow.security.secrets import Secrets, SecretSource, source_from
from texoflow.spec.fields import object_of
from texoflow.spec.flow import FlowSpec
from texoflow.spec.nodes import OutputNode, ToolNode
from texoflow.spec.yamlio import load_flow

MIN_SEAL = 12
"""How much of a seal an answer must give (the terminal shows a shortened one)."""
STOPPED = "The run was stopped before it ended. Resume it to go on from the last finished step."

NodeResult = NodeRecord
"""What one node did in a run: status, output, cost, attempts, time and details."""


@dataclass
class RunResult:
    """The result of ``run()`` or ``resume()``."""

    run_id: str
    status: RunStatus
    outputs: dict[str, Any] = field(default_factory=dict)
    cost_usd: float = 0.0
    duration_s: float = 0.0
    nodes: dict[str, NodeResult] = field(default_factory=dict)
    error: str | None = None
    pending: list[ApprovalRequest] = field(default_factory=list)
    """For a paused run: the approvals it waits for."""

    @property
    def ok(self) -> bool:
        """Whether the run completed."""
        return self.status == "completed"

    def raise_for_status(self) -> RunResult:
        """This result if the run completed; otherwise a RunError saying why not."""
        if self.status == "completed":
            return self
        if self.status == "paused":
            nodes = ", ".join(p.node for p in self.pending)
            raise RunError(
                f"Run {self.run_id} is paused for approval at {nodes}.",
                "Look at result.pending[0].value, then continue with flow.resume("
                f"'{self.run_id}', approved=True, seal=result.pending[0].seal) (or False).",
                code="paused",
            )
        if self.status == "rejected":
            raise RunError(
                f"Run {self.run_id} was stopped: an approval was rejected.",
                "Nothing after the approval ran. Start a new run with other inputs.",
                code="rejected",
            )
        # ``error`` is written out already ("error: ...", then "Fix: ..."): take it apart again.
        message, _, fix = (self.error or "").removeprefix("error: ").partition("\n  Fix: ")
        raise RunError(
            message or f"Run {self.run_id} failed.",
            fix or "See which step failed in the result's nodes.",
            code="run_failed",
        )


def _fingerprint(spec: FlowSpec, plan: Plan, runtime: Runtime) -> str:
    """Changes when anything that decides what a run does changes: the flow, texo.toml (models,
    providers, tools), any library agent, any prompt or instructions file it uses, or the Python
    code of its tools (``Tools.pin`` says what that covers). A paused run must not continue with
    behaviour the person approving it never saw."""
    project = runtime.project
    library = {k: d.model.model_dump(mode="json") for k, d in sorted(project.agents().items())}
    texts: list[str] = []
    tools: set[str] = set()
    skills = {name for a in project.agents().values() for name in a.model.skills}
    stack = [plan]
    inline: dict[str, Any] = {}
    while stack:
        current = stack.pop()
        for node in current.nodes.values():
            node_spec = node.spec
            for name in ("prompt", "system"):
                value = getattr(node_spec, name, None)
                if isinstance(value, str):
                    texts.append(value)
            if isinstance(node_spec, ToolNode):
                tools.add(node_spec.tool)
            for agent in (node.agent, *node.agents.values()):
                if agent is not None:
                    tools |= tools_of(agent, project)
                    skills |= set(agent.skills)
                    inline[f"{current.name}.{node.id}"] = agent.model_dump(mode="json")
                    if agent.instructions:
                        texts.append(agent.instructions)
            if node.body is not None:
                stack.append(node.body)
    texts += [a.model.instructions for a in project.agents().values() if a.model.instructions]
    data = {
        "flow": spec.model_dump(mode="json", by_alias=True),
        "project": _settings(project),
        "library": library,
        "agents": inline,
        # By name: two files that swap their texts are a change too.
        "texts": {x: runtime.text(x) for x in texts},
        "tools": runtime.tools.pin(sorted(tools)),
    }
    if skills:
        data["skills"] = {name: asdict(project.skill(name)) for name in sorted(skills)}
    text = json.dumps(data, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _settings(project: Project) -> dict[str, Any]:
    """``texo.toml`` as a fingerprint counts it.

    A run that was paused with an older version must go on with this one. So what came later is
    left out as long as the project does not use it: ``mcp`` and ``api`` came with 0.3.0.
    """
    settings = project.config.model_dump(mode="json")
    for provider in settings["providers"].values():
        if provider["api"] is None:
            del provider["api"]
    if not settings["mcp"]:
        del settings["mcp"]
    for tool in settings["tools"].values():
        if tool["mcp"] is None:
            del tool["mcp"]
    return settings


def _check_inputs(spec: FlowSpec, values: Mapping[str, Any]) -> dict[str, Any]:
    """The run's inputs, checked against the workflow's, with defaults filled in."""
    bad = [str(name) for name in values if not isinstance(name, str) or name.startswith("_")]
    if bad:
        raise RunError(
            f"Input names may not start with '_': {', '.join(sorted(bad))}.",
            "Rename the inputs in the flow and in the call.",
            code="bad_input",
        )
    given = ensure_json(dict(values), "The run inputs")
    unknown = sorted(set(given) - set(spec.inputs))
    if unknown:
        declared = ", ".join(spec.inputs) or "none"
        raise RunError(
            f"Unknown input(s): {', '.join(unknown)}. The flow takes: {declared}.",
            "Fix the input names, or declare them under inputs: in the flow.",
            code="unknown_input",
        )
    for name, field_spec in spec.inputs.items():
        if name not in given:
            if field_spec.default is None and field_spec.required:
                # run() has arguments of its own with these names.
                own = name in {"approve", "inputs"}
                how = f"inputs={{'{name}': ...}}" if own else f"{name}=..."
                raise RunError(
                    f"Missing input '{name}' ({field_spec.kind}).",
                    f"Pass {how} to run(), or -i {name}=... to texo run.",
                    code="missing_input",
                )
            continue
        found = problems(given[name], field_spec, name)
        if found:
            raise RunError(
                f"Input {'; '.join(found)}.",
                "Pass a value of the declared type.",
                code="bad_input",
            )
    filled = with_defaults(given, object_of(dict(spec.inputs)))
    checked: dict[str, Any] = ensure_json(filled, "The run inputs with their defaults")
    return checked


class Workflow:
    """A loaded, checked workflow, ready to run."""

    def __init__(
        self,
        spec: FlowSpec,
        plan: Plan,
        runtime: Runtime,
        *,
        path: Path | None = None,
        warnings: list[Diagnostic] | None = None,
        approve: ApproveCallback | None = None,
    ) -> None:
        self.spec = spec
        self.plan = plan
        self.runtime = runtime
        self.path = path
        self.warnings = warnings or []
        self.approve = approve
        self.fingerprint = _fingerprint(spec, plan, runtime)
        self._executor = Executor()

    @property
    def name(self) -> str:
        """The ``name:`` in the workflow file."""
        return self.spec.name

    @property
    def project(self) -> Project:
        """The project the workflow belongs to."""
        return self.runtime.project

    def __repr__(self) -> str:
        return f"Workflow(name={self.name!r}, nodes={len(self.plan.nodes)})"

    # ------------------------------------------------------------------ run

    def run(
        self,
        inputs: Mapping[str, Any] | None = None,
        *,
        approve: ApproveCallback | None = None,
        **values: Any,
    ) -> RunResult:
        """Run the workflow: ``run(ticket="...")`` or ``run(inputs={"ticket": "..."})``.

        Without an ``approve`` callback, a run that reaches a ``human_approval`` node pauses
        and returns ``status="paused"``; continue it with ``resume(run_id, approved=...)``.
        """
        return _sync(self.arun(inputs, approve=approve, **values))

    async def arun(
        self,
        inputs: Mapping[str, Any] | None = None,
        *,
        approve: ApproveCallback | None = None,
        **values: Any,
    ) -> RunResult:
        """The async form of ``run()``."""
        if inputs is not None and values:
            raise RunError(
                "Pass inputs either as keywords or as inputs={...}, not both.",
                "Use one of the two forms.",
                code="bad_input",
            )
        if inputs is not None and not isinstance(inputs, Mapping):
            raise RunError(
                f"Inputs are given by name, not as one {type(inputs).__name__}.",
                "Write flow.run(name=value) or flow.run({'name': value}).",
                code="bad_input",
            )
        checked = _check_inputs(self.spec, dict(inputs) if inputs is not None else values)
        run_id = uuid.uuid4().hex
        now = time.time()
        store = self.runtime.store
        with store.held_open():
            store.start(
                RunRecord(
                    run_id=run_id,
                    flow=self.name,
                    fingerprint=self.fingerprint,
                    status="running",
                    inputs=redact_value(checked),
                    started=now,
                    updated=now,
                )
            )
            return await self._execute(run_id, checked, approve=approve or self.approve)

    def resume(
        self,
        run_id: str,
        approved: bool | None = None,
        *,
        note: str | None = None,
        node: str | None = None,
        seal: str | None = None,
        approve: ApproveCallback | None = None,
    ) -> RunResult:
        """Continue a paused, failed or interrupted run from its last checkpoint.

        Finished nodes are not run again. For a paused run, ``approved`` decides the waiting
        approval (name it with ``node`` when several are waiting). When the answer comes from a
        person who saw the value earlier, pass that request's ``seal`` too: if something else is
        waiting by now, the answer is refused.
        """
        return _sync(
            self.aresume(run_id, approved, note=note, node=node, seal=seal, approve=approve)
        )

    async def aresume(
        self,
        run_id: str,
        approved: bool | None = None,
        *,
        note: str | None = None,
        node: str | None = None,
        seal: str | None = None,
        approve: ApproveCallback | None = None,
    ) -> RunResult:
        """The async form of ``resume()``."""
        check_run_id(run_id)
        store = self.runtime.store
        record = store.get(run_id)
        if record is None:
            raise RunError(
                f"There is no run {run_id} in this project's history.",
                "Check the run id, and that you loaded the flow from the same project.",
                code="unknown_run",
            )
        if record.flow != self.name or record.fingerprint != self.fingerprint:
            raise RunError(
                f"Run {run_id} was started with a different version of '{record.flow}'.",
                "A changed flow or agent cannot continue an old run; start a new run instead.",
                code="flow_changed",
            )
        if record.status in {"completed", "rejected"}:
            raise RunError(
                f"Run {run_id} has already finished ({record.status}).",
                "Start a new run instead.",
                code="finished",
            )
        decisions = self._decisions(record, approved, note, node, seal)
        if not store.claim(run_id, record.status):
            raise RunError(
                f"Run {run_id} is being continued somewhere else, or is still running.",
                "Wait for it to finish. A run left 'running' by a crashed process can be "
                f"resumed {int(STALE_AFTER_S // 60)} minutes after its last step.",
                code="busy",
            )
        with store.held_open():
            return await self._execute(
                run_id,
                record.inputs,
                approve=approve or self.approve,
                decisions=decisions,
                done=store.nodes(run_id),
                spent=record.cost_usd,
            )

    def waiting(self, run_id: str) -> list[ApprovalRequest]:
        """The approvals a paused run waits for, with their values, also from another process."""
        check_run_id(run_id)
        record = self.runtime.store.get(run_id)
        if record is None or record.flow != self.name or record.status != "paused":
            return []
        saved = self.runtime.store.nodes(run_id)
        return [
            ApprovalRequest(
                run_id=run_id,
                node=str(p["node"]),
                message=str(p["message"]),
                value=saved[p["node"]].output if p["node"] in saved else None,
            )
            for p in record.pending or []
        ]

    def _decisions(
        self,
        record: RunRecord,
        approved: bool | None,
        note: str | None,
        node: str | None,
        seal: str | None,
    ) -> dict[str, Decision]:
        """The answer to a waiting approval, by step. Refused unless it is clear what it answers."""
        if approved is not None and not isinstance(approved, bool):
            raise RunError(
                "approved must be True or False.", "Pass approved=True or approved=False."
            )
        waiting = [str(p.get("node")) for p in record.pending or []]
        if approved is None:
            return {}
        if record.status != "paused":
            raise RunError(
                f"Run {record.run_id} is not waiting for an approval ({record.status}).",
                "Call resume(run_id) without approved= to continue it.",
                code="not_paused",
            )
        if seal is not None:
            sealed = [
                r.node
                for r in self.waiting(record.run_id)
                if len(seal) >= MIN_SEAL and r.seal.startswith(seal) and node in {None, r.node}
            ]
            if not sealed:
                raise RunError(
                    f"This answer is not for the value that run {record.run_id} waits with now.",
                    f"Read what is waiting (at {', '.join(waiting)}), then answer again.",
                    code="stale_answer",
                )
            node = sealed[0]
        target = node if node is not None else (waiting[0] if len(waiting) == 1 else None)
        if target is None:
            raise RunError(
                f"Run {record.run_id} waits for several approvals: {', '.join(waiting)}.",
                "Say which one with resume(run_id, approved=..., node='<id>').",
                code="which_approval",
            )
        if target not in waiting:
            raise RunError(
                f"Run {record.run_id} is not waiting for an approval at '{target}'.",
                f"It waits at: {', '.join(waiting) or 'nothing'}.",
                code="not_pending",
            )
        return {target: Decision(approved=approved, note=note)}

    async def _execute(
        self,
        run_id: str,
        inputs: dict[str, Any],
        *,
        approve: ApproveCallback | None,
        decisions: dict[str, Decision] | None = None,
        done: dict[str, NodeRecord] | None = None,
        spent: float = 0.0,
    ) -> RunResult:
        """Run the plan from where it stands, and save how it ended.

        ``done`` holds the steps of an earlier part of the run and ``spent`` what they cost.
        """
        runtime = self.runtime
        store = runtime.store
        started = time.perf_counter()
        budget = self._budget(run_id, spent)
        ctx = RunContext(
            runtime=runtime,
            run_id=run_id,
            budget=budget,
            secrets=Secrets(runtime.secret_source, self.plan.secrets),
            grant=Grant.of(self.spec.permissions, "flow"),
            approve=approve,
            decisions=dict(decisions or {}),
            on_spend=lambda: store.save_spend(run_id, budget.spent),
            max_steps=self.spec.limits.max_steps,
            max_delegations=self.spec.limits.max_delegations,
        )
        scope = Scope(inputs=inputs)
        prior = {k: v for k, v in (done or {}).items() if v.status in {"completed", "skipped"}}

        status: RunStatus = "completed"
        error: str | None = None
        pending: list[ApprovalRequest] = []
        outputs: dict[str, Any] = {}

        def ended(status: RunStatus, error: str | None) -> RunRecord:
            return RunRecord(
                run_id=run_id,
                flow=self.name,
                fingerprint=self.fingerprint,
                status=status,
                inputs=redact_value(inputs),  # a resumed run sees masked secrets, by design
                outputs=outputs if status == "completed" else None,
                cost_usd=budget.spent,
                error=error,
                pending=(
                    [{"node": p.node, "message": p.message} for p in pending] if pending else None
                ),
            )

        ctx.emit("run_started", resumed=bool(done))
        alive = asyncio.create_task(_signs_of_life(store, run_id, budget))
        timeout = self.spec.limits.timeout_s
        try:
            ctx.check_servers(runtime.tools.pinned)
            async with runtime.providers.session(), asyncio.timeout(timeout) as clock:
                ctx.clock.start(clock)
                outcome = await self._executor.graph(
                    ctx,
                    self.plan,
                    scope,
                    budget,
                    record=partial(store.save_node, run_id),
                    done=prior,
                )
            pending = outcome.pending
            if outcome.rejected:
                status = "rejected"
            elif pending:
                status = "paused"
            else:
                outputs = redact_value(self._outputs(scope))
        except RunError as exc:
            status, error = "failed", str(exc)
        except TimeoutError:
            status = "failed"
            error = RunError(
                f"The run took longer than the flow's timeout ({timeout:g} s).",
                "Raise limits.timeout_s in the flow, or make the work smaller.",
                code="timeout",
            ).diagnostic.render()
        except BaseException:  # stopped from outside: the caller's timeout, Ctrl+C, a bug
            with suppress(Exception):  # what stopped it matters more than a full disk
                _masked_again(store, run_id)
                store.update(ended("failed", STOPPED))
            ctx.emit("run_finished", status="failed", cost_usd=budget.spent)
            raise
        finally:
            alive.cancel()
            await ctx.close()
        nodes = _masked_again(store, run_id)
        error = error and redact(error)
        pending = [replace(request) for request in pending]  # makes its value again, masked
        store.update(ended(status, error))
        ctx.emit("run_finished", status=status, cost_usd=budget.spent)
        return RunResult(
            run_id=run_id,
            status=status,
            outputs=outputs,
            cost_usd=budget.spent,
            duration_s=time.perf_counter() - started,
            nodes=nodes,
            error=error,
            pending=pending,
        )

    def _budget(self, run_id: str, spent: float) -> Budget:
        """What this run may cost, inside what the project may spend today."""
        store = self.runtime.store
        everywhere = self.project.config.limits
        limit = tightest(self.spec.limits.max_cost_usd, everywhere.max_cost_usd_per_run)
        from_flow = limit == self.spec.limits.max_cost_usd
        return Budget(
            max_cost_usd=limit,
            label=f"this run of '{self.name}'",
            where=(
                "limits.max_cost_usd in the flow"
                if from_flow
                else "limits.max_cost_usd_per_run in texo.toml"
            ),
            spent=spent,
            parent=daily(
                everywhere.max_cost_usd_per_day,
                lambda: store.spent_since(day_start(), exclude=run_id),
                spent=spent,
            ),
        )

    def _outputs(self, scope: Scope) -> dict[str, Any]:
        """The outputs of the workflow, from the results of its steps."""
        setters = {
            key: node_id
            for node_id in self.plan.order
            if isinstance(spec := self.plan.nodes[node_id].spec, OutputNode)
            for key in spec.values
        }
        values: dict[str, Any] = {}
        for key, source in self.plan.outputs.items():
            if key in setters:
                node_id = setters[key]
                produced = scope.results.get(node_id)
                values[key] = produced.get(key) if isinstance(produced, dict) else None
            else:
                values[key] = resolve(source, scope)
            if values[key] is None:  # for one, because the step it comes from was left out
                values[key] = self.spec.outputs[key].default
        outputs: dict[str, Any] = ensure_json(values, "The flow outputs")
        return outputs

    def history(self, limit: int = 20) -> list[RunRecord]:
        """Recent runs of this workflow, newest first."""
        return self.runtime.store.recent(limit, flow=self.name)


async def _signs_of_life(store: RunStore, run_id: str, budget: Budget) -> None:
    """Say now and then that a run is still at work, however long one step or a person takes.

    Otherwise it would look like one whose program crashed, and could be continued elsewhere.
    """
    while True:
        await asyncio.sleep(STALE_AFTER_S / 4)
        with suppress(RunError):  # the next step to be saved says what is wrong
            store.save_spend(run_id, budget.spent)


def _masked_again(store: RunStore, run_id: str) -> dict[str, NodeRecord]:
    """The saved steps of a run that has just ended, with all the secrets masked it used.

    A secret is known, and masked, from the moment a step first uses it. A step before that can
    have had the same text in its output, or in its error.
    """
    saved = store.nodes(run_id)
    masked = {
        node_id: replace(
            node,
            output=redact_value(node.output),
            meta=redact_value(node.meta),
            error=node.error and redact(node.error),
        )
        for node_id, node in saved.items()
    }
    if masked != saved:
        for node in masked.values():  # all of them: the history lists steps as they were saved
            store.save_node(run_id, node)
    return masked


def _sync(coroutine: Coroutine[Any, Any, RunResult]) -> RunResult:
    if not in_event_loop():
        return asyncio.run(coroutine)
    coroutine.close()
    raise RunError(
        "run() and resume() cannot be called from async code.",
        "Use 'await flow.arun(...)' or 'await flow.aresume(...)' instead.",
        code="in_event_loop",
    )


def load(
    path: str | Path,
    *,
    project: Project | str | Path | None = None,
    provider: Provider | None = None,
    providers: Mapping[str, Provider] | None = None,
    tools: Mapping[str, ToolFunction] | None = None,
    secrets: Mapping[str, str] | SecretSource | None = None,
    store: RunStore | None = None,
    checkpoints: bool = True,
    http_transport: Any = None,
    resolver: Resolver | None = None,
    provider_http_client: Any = None,
    on_event: EventCallback | None = None,
    approve: ApproveCallback | None = None,
    record: str | Path | None = None,
) -> Workflow:
    """Load and check a ``*.flow.yaml`` file. Raises ``CompileError`` listing every problem.

    - ``provider`` answers every model call (tests use ``FakeProvider``); ``providers`` maps
      provider names from ``texo.toml`` to providers.
    - ``tools`` maps tool names to Python functions (instead of importing them).
    - ``secrets`` is a mapping or function for secret values (default: the OS keychain).
    - ``http_transport`` (httpx) is used by http nodes, ``provider_http_client`` (an
      ``httpx2.AsyncClient``) by the provider SDKs; both exist for tests and proxies. A client
      you pass is yours to close, and works on one event loop: with it, use ``arun()`` from your
      own loop, not several ``run()`` calls.
    - Runs are kept in ``.texo/runs.sqlite``; ``checkpoints=False`` keeps them in memory only.
    - ``record`` saves every model answer to a recording file (for ``texo test`` and replay:
      ``provider=Replayer(path)``). Secret values in answers are masked.
    """
    if approve is not None and not callable(approve):
        raise RunError(
            "approve must be a function that is given the request and returns True or False.",
            "Pass a function, or leave it out and answer with flow.resume(...).",
            code="bad_approve",
        )
    file = Path(path)
    doc = load_flow(file)
    if project is None:
        found = Project.find(file.resolve().parent)
    elif isinstance(project, Project):
        found = project
    else:
        found = Project.load(Path(project))
    result = compile_document(doc, found)
    plan = result.raise_for_errors()
    source = source_from(secrets, found.root)
    if store is None:
        store = SqliteStore(found.root / ".texo" / DB_NAME) if checkpoints else MemoryStore()
    runtime = Runtime(
        project=found,
        providers=Providers(
            found,
            provider,
            providers,
            secret_source=source,
            http_client=provider_http_client,
            record=Path(record) if record is not None else None,
        ),
        tools=Tools(found, tools),
        secret_source=source,
        store=store,
        http_transport=http_transport,
        resolver=resolver,
        on_event=on_event,
    )
    return Workflow(doc.model, plan, runtime, path=file, warnings=result.warnings, approve=approve)
