"""Runs started, answered and stopped from the Studio.

The Studio only ever runs workflows that are saved in the project, exactly as ``texo run``
does: same checks, budgets, permissions and history.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from texoflow.errors import RunError, TexoError
from texoflow.runtime.checkpoints import (
    DB_NAME,
    NodeRecord,
    RunRecord,
    RunStore,
    SqliteStore,
    check_run_id,
)
from texoflow.runtime.context import Event, approval_seal
from texoflow.security.redact import log
from texoflow.studio.workspace import ConflictError, NotFoundError, Workspace
from texoflow.workflow import RunResult, Workflow, load

MAX_ACTIVE = 8
STOPPED = "Stopped in the Studio."
Publish = Callable[[dict[str, Any]], None]
Start = Callable[[Workflow], Awaitable[RunResult]]


class Runs:
    """The runs of one project, live and past."""

    def __init__(
        self, workspace: Workspace, publish: Publish, load_options: Mapping[str, Any] | None = None
    ) -> None:
        self.workspace = workspace
        self.publish = publish
        self._options = dict(load_options or {})
        """Extra arguments for ``load()``; tests pass a fake provider."""
        self._active: dict[str, asyncio.Task[RunResult]] = {}
        self._starting = 0
        self._working: dict[str, set[str]] = {}
        """The steps of each live run that are working now (results are saved as steps end)."""

    # -------------------------------------------------------------- history

    def recent(self, file: str, limit: int = 20) -> list[dict[str, Any]]:
        """The latest runs of the workflow in ``workflows/<file>.flow.yaml``, newest first.

        ``stale`` marks one that waits for an answer but was started with a different version
        of the workflow, so no answer can continue it.
        """
        path = self.workspace.flow_path(file)
        names = {f["flow"] for f in self.workspace.flows() if f["name"] == file}
        store = self._store()
        if store is None:
            return []
        runs = [r for name in names for r in store.recent(limit, flow=name)]
        now = self._version(path) if any(r.status == "paused" for r in runs) else None
        return [
            {
                **_summary(r),
                "stale": r.status == "paused" and now is not None and r.fingerprint != now,
            }
            for r in runs
        ]

    def get(self, run_id: str) -> dict[str, Any]:
        """One run with every step's result, as saved (secret values are already masked)."""
        check_run_id(run_id)
        store = self._store()
        record = store.get(run_id) if store is not None else None
        if store is None or record is None:
            raise NotFoundError(
                f"There is no run {run_id} in this project's history.",
                "Pick a run from the list, or start a new one.",
                code="unknown_run",
            )
        nodes = store.nodes(run_id)
        return {
            **_summary(record),
            "inputs": record.inputs,
            "outputs": record.outputs or {},
            "error": record.error,
            "active": run_id in self._active,
            "working": sorted(self._working.get(run_id, ())),
            "nodes": {k: _node(v) for k, v in nodes.items()},
            "pending": [
                {
                    "node": p["node"],
                    "message": p["message"],
                    "value": value,
                    # As the seal sees it: a browser rounds whole numbers above 2**53.
                    "text": value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, indent=2),
                    "seal": approval_seal(run_id, p["node"], value),
                }
                for p in record.pending or []
                for value in [nodes[p["node"]].output if p["node"] in nodes else None]
            ],
        }

    def _store(self) -> RunStore | None:
        """The run history; None before the first run (looking must not create files)."""
        path = self.workspace.root / ".texo" / DB_NAME
        return SqliteStore(path) if path.is_file() else None

    # -------------------------------------------------------------- control

    async def start(self, flow: str, inputs: Mapping[str, Any]) -> str:
        path = self.workspace.flow_path(flow)
        return await self._begin(path, lambda w: w.arun(inputs=dict(inputs)))

    async def resume(
        self,
        run_id: str,
        *,
        approved: bool | None = None,
        node: str | None = None,
        note: str | None = None,
        seal: str | None = None,
    ) -> str:
        """Answer a waiting approval, or continue a failed or interrupted run.

        An answer carries the ``seal`` of the value the person saw. If that is not the value
        that is waiting, the answer was meant for something else and is refused.
        """
        shown = await asyncio.to_thread(self.get, run_id)
        waiting = {p["node"]: p["seal"] for p in shown["pending"]}
        if approved is not None and node in waiting and waiting[node] != seal:
            raise ConflictError(
                "This answer is not for the value that is waiting now.",
                "Reload the page, read the value, then answer again.",
                code="stale_answer",
            )
        if approved is not None:
            seal = seal or ""  # matches nothing, should the step start to wait just now
        path = await asyncio.to_thread(self._file_of, run_id, shown["flow"])
        return await self._begin(
            path, lambda w: w.aresume(run_id, approved, node=node, note=note, seal=seal)
        )

    async def stop(self, run_id: str) -> None:
        """End a run now. Steps already finished are kept; it can be continued later."""
        check_run_id(run_id)
        task = self._active.get(run_id)
        if task is None:
            raise NotFoundError(
                f"Run {run_id} is not running here.",
                "It may have finished already, or it was started outside the Studio.",
                code="not_running",
            )
        task.cancel()
        await asyncio.wait({task})

    async def close(self) -> None:
        tasks = list(self._active.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)

    async def _begin(self, path: Path, start: Start) -> str:
        """Start work on a workflow and return its run id once the run has really begun.

        Problems found before that (inputs, the flow itself, a stale approval) raise here.
        """
        if len(self._active) + self._starting >= MAX_ACTIVE:
            raise RunError(
                f"{MAX_ACTIVE} runs are already in progress.",
                "Wait for one to finish, or stop one.",
                code="busy",
            )
        self._starting += 1
        try:
            began: asyncio.Future[str] = asyncio.get_running_loop().create_future()

            def on_event(event: Event) -> None:
                if not began.done():
                    began.set_result(event.run_id)
                self._track(event)
                self._announce(event)

            options = {"project": await asyncio.to_thread(self.workspace.project), **self._options}
            workflow = await asyncio.to_thread(load, path, on_event=on_event, **options)
            task = asyncio.create_task(self._watch_over(workflow, start, began))
            task.add_done_callback(_collect)
            either: set[asyncio.Future[Any]] = {task, began}
            await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
            if not began.done():
                await task  # raises what went wrong before the run began
                raise RunError(
                    "The run ended before it began.",
                    "Try again. If it happens every time, try the same run with texo run.",
                    code="internal",
                )
            run_id = began.result()
            if not task.done():
                self._active[run_id] = task
                task.add_done_callback(lambda _: self._forget(run_id))
            else:
                self._forget(run_id)
            return run_id
        finally:
            self._starting -= 1

    async def _watch_over(
        self, workflow: Workflow, start: Start, began: asyncio.Future[str]
    ) -> RunResult:
        """Run to the end. A run that was cut short is saved as failed (``Workflow`` does that);
        this adds why."""
        try:
            return await start(workflow)
        except asyncio.CancelledError:
            self._say_why(workflow, began, STOPPED)
            raise
        except Exception as exc:
            if began.done():  # before that, _begin reports it to whoever pressed Run
                log.error("texoflow: a Studio run failed unexpectedly: %s", type(exc).__name__)
                self._say_why(
                    workflow, began, f"The run failed unexpectedly ({type(exc).__name__})."
                )
            raise

    def _say_why(self, workflow: Workflow, began: asyncio.Future[str], why: str) -> None:
        if not began.done() or began.cancelled():
            return
        run_id = began.result()
        store = workflow.runtime.store
        record = store.get(run_id)
        if record is not None and record.status == "failed":
            store.update(dataclasses.replace(record, error=why))

    def _track(self, event: Event) -> None:
        working = self._working.setdefault(event.run_id, set())
        if event.node is None:
            return
        if event.kind == "node_started":
            working.add(event.node)
        elif event.kind not in {"node_retry", "permission_denied", "warning"}:
            working.discard(event.node)

    def _forget(self, run_id: str) -> None:
        self._active.pop(run_id, None)
        self._working.pop(run_id, None)

    def _announce(self, event: Event) -> None:
        self.publish(
            {
                "type": "run",
                "kind": event.kind,
                "run_id": event.run_id,
                "node": event.node,
                "data": dict(event.data),
            }
        )

    def _file_of(self, run_id: str, flow_name: str) -> Path:
        """The file a run goes on with. Runs are saved under the flow's name; when several files
        have that name, it is the one this run was started with."""
        named = [f["name"] for f in self.workspace.flows() if f["flow"] == flow_name]
        paths = [self.workspace.flow_path(name) for name in named or [flow_name]]
        store = self._store()
        record = store.get(run_id) if store is not None and len(paths) > 1 else None
        if record is not None:
            for path in paths:
                if self._version(path) == record.fingerprint:
                    return path
        return paths[0]

    def _version(self, path: Path) -> str | None:
        """What the runs of this file are compared with; None while it has a mistake in it."""
        try:
            return load(path, project=self.workspace.project(), **self._options).fingerprint
        except TexoError:
            return None


def _collect(task: asyncio.Task[RunResult]) -> None:
    """Take a task's exception, so asyncio never logs its traceback (it could hold a key)."""
    if not task.cancelled():
        task.exception()


def _summary(record: RunRecord) -> dict[str, Any]:
    return {
        "run_id": record.run_id,
        "flow": record.flow,
        "status": record.status,
        "cost_usd": record.cost_usd,
        "started": record.started,
        "updated": record.updated,
    }


def _node(record: NodeRecord) -> dict[str, Any]:
    # Not ``asdict``: it would copy every output, however large, only to write it as JSON.
    return {field.name: getattr(record, field.name) for field in dataclasses.fields(record)}
