"""Run history that is deleted, damaged, shared or long."""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import RunError
from texoflow.runtime.checkpoints import MemoryStore, NodeRecord, RunRecord

FLOW = "inputs: {n: {type: integer}}\nnodes: {t: {type: transform, set: {n: $inputs.n}}}\n"


def record(
    run_id: str, *, flow: str = "f", status: str = "completed", cost: float = 0
) -> RunRecord:
    return RunRecord(run_id, flow, "x", status, {}, cost_usd=cost, started=float(int(run_id, 16)))  # type: ignore[arg-type]  # status literal


def test_a_deleted_history_is_made_again(make_flow: FlowFactory, project_copy: Path) -> None:
    flow = make_flow(FLOW)
    assert flow.run(n=1).ok
    shutil.rmtree(project_copy / ".texo")  # the guide says this is fine
    assert flow.run(n=2).ok
    assert len(flow.history()) == 1
    (project_copy / ".texo" / "runs.sqlite").unlink()
    assert flow.run(n=3).ok


def test_a_damaged_history_says_what_to_do(make_flow: FlowFactory, project_copy: Path) -> None:
    (project_copy / ".texo").mkdir()
    (project_copy / ".texo" / "runs.sqlite").write_bytes(b"not a database" * 100)
    with pytest.raises(RunError, match="history") as caught:
        make_flow(FLOW).run(n=1)
    assert "delete it" in caught.value.fix


def test_a_file_in_the_place_of_the_folder(make_flow: FlowFactory, project_copy: Path) -> None:
    (project_copy / ".texo").write_text("", encoding="utf-8")
    with pytest.raises(RunError, match="history"):
        make_flow(FLOW).run(n=1)


def test_nothing_is_open_after_a_run(make_flow: FlowFactory, project_copy: Path) -> None:
    make_flow(FLOW).run(n=1)
    folder = project_copy / ".texo"
    assert {p.name for p in folder.iterdir()} == {".gitignore", "runs.sqlite"}  # no -wal, no -shm


def test_the_file_stays_open_during_a_run(make_flow: FlowFactory, project_copy: Path) -> None:
    seen: list[bool] = []
    wal = project_copy / ".texo" / "runs.sqlite-wal"
    make_flow(FLOW, on_event=lambda _: seen.append(wal.exists())).run(n=1)
    assert seen
    assert all(seen)


def test_history_of_one_workflow_is_not_hidden_by_others(make_flow: FlowFactory) -> None:
    first, second = make_flow(FLOW, "first"), make_flow(FLOW, "second")
    run = first.run(n=1)
    for _ in range(6):
        second.run(n=1)
    assert [r.run_id for r in first.history(1)] == [run.run_id]


def test_history_in_memory_is_newest_first_and_a_copy(make_flow: FlowFactory) -> None:
    flow = make_flow(FLOW, checkpoints=False)
    runs = [flow.run(n=n) for n in range(3)]
    assert [r.run_id for r in flow.history()] == [r.run_id for r in reversed(runs)]
    assert all(r.started for r in flow.history())
    runs[0].nodes["t"].output["n"] = "changed"
    assert flow.runtime.store.nodes(runs[0].run_id)["t"].output == {"n": 0}


@pytest.mark.parametrize("checkpoints", [True, False])
def test_runs_of_the_same_moment_are_newest_first(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch, checkpoints: bool
) -> None:
    flow = make_flow(FLOW, checkpoints=checkpoints)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)  # Windows moves its clock every 16 ms
    runs = [flow.run(n=n) for n in range(4)]
    assert [r.run_id for r in flow.history()] == [r.run_id for r in reversed(runs)]


def test_history_in_memory_does_not_grow_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(MemoryStore, "MAX_RUNS", 3)
    store = MemoryStore()
    ids = [f"{n:032x}" for n in range(1, 8)]
    for run_id in ids:
        store.start(record(run_id, status="running"))
        store.save_node(run_id, NodeRecord("n", "completed", output=1))
        status = "paused" if run_id == ids[0] else "completed"
        store.update(record(run_id, status=status, cost=1.0))
    assert [r.run_id for r in store.recent()] == [ids[6], ids[5], ids[0]]  # the paused one stays
    assert store.nodes(ids[1]) == {}
    assert store.spent_since(0) == 7.0  # the daily limit still sees all of them


class LookedAt(RunRecord):
    """A run at which another thread does something, at the moment this one looks at it."""

    meanwhile: Callable[[], object] | None = None

    def __getattribute__(self, name: str) -> Any:
        act = object.__getattribute__(self, "meanwhile")
        if act is not None and name in {"flow", "status", "updated"}:
            self.meanwhile = None
            thread = threading.Thread(target=act)
            thread.start()
            thread.join(0.3)  # the store may let it wait until this look is over
        return object.__getattribute__(self, name)


@pytest.mark.parametrize(
    "look",
    [
        lambda store: store.spent_since(0),
        lambda store: store.recent(),
        lambda store: store.start(record("f0", status="running")),  # looks for one to drop
    ],
    ids=["spent_since", "recent", "start"],
)
def test_threads_may_share_a_history_in_memory(
    monkeypatch: pytest.MonkeyPatch, look: Callable[[MemoryStore], object]
) -> None:
    monkeypatch.setattr(MemoryStore, "MAX_RUNS", 2)
    store = MemoryStore()
    looked_at = LookedAt(**vars(record("a0", status="running", cost=1)))
    store.start(looked_at)
    store.start(record("b0", status="running", cost=1))
    kept = next(r for r in store.recent() if r.run_id == "a0")
    kept.meanwhile = lambda: store.start(record("c0", status="running"))  # type: ignore[attr-defined]  # it is a LookedAt
    look(store)
    deadline = time.monotonic() + 5
    while store.get("c0") is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert store.get("c0") is not None


def test_only_one_thread_can_go_on_with_a_run_in_memory() -> None:
    store = MemoryStore()
    store.start(LookedAt(**vars(record("a0", status="paused"))))
    others: list[bool] = []
    kept = store.get("a0")
    kept.meanwhile = lambda: others.append(store.claim("a0", "paused"))  # type: ignore[union-attr]  # it is a LookedAt
    mine = store.claim("a0", "paused")
    deadline = time.monotonic() + 5
    while not others and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted([mine, *others]) == [False, True]


def test_a_locked_history_is_an_error_with_a_fix(
    make_flow: FlowFactory, project_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = make_flow(FLOW)
    flow.run(n=1)
    monkeypatch.setattr("texoflow.runtime.checkpoints.LOCK_WAIT_S", 0.05)
    other = sqlite3.connect(project_copy / ".texo" / "runs.sqlite")
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(RunError, match="locked"):
            flow.run(n=2)
    finally:
        other.close()
