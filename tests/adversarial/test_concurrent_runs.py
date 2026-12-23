"""Many runs at once, in threads and in several programs, share one history file safely."""

from __future__ import annotations

import asyncio
import multiprocessing
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import load
from texoflow.providers import FakeProvider
from texoflow.runtime.checkpoints import NodeRecord, RunRecord, SqliteStore

FLOW = """
inputs:
  n: {type: integer}
outputs:
  n: {type: integer, from: $last.n}
nodes:
  one: {type: transform, set: {n: $inputs.n}}
  left: {type: transform, set: {n: $one.n}}
  right: {type: transform, set: {n: $one.n}}
  last: {type: transform, set: {n: $left.n, m: $right.n}}
edges:
  - [one, left]
  - [one, right]
  - [left, last]
  - [right, last]
"""
STEPS = {"one", "left", "right", "last"}
PROGRAMS = 3


def intact(path: Path) -> bool:
    with closing(sqlite3.connect(path)) as conn:
        found = conn.execute("PRAGMA integrity_check").fetchone()[0]
    return bool(found == "ok")


def test_threads_share_one_flow(make_flow: FlowFactory, project_copy: Path) -> None:
    flow = make_flow(FLOW)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda n: flow.run(n=n), range(40)))
    assert [r.raise_for_status().outputs for r in results] == [{"n": n} for n in range(40)]
    assert len({r.run_id for r in results}) == 40
    for n, result in enumerate(results):
        saved = flow.runtime.store.nodes(result.run_id)
        assert set(saved) == STEPS
        assert saved["last"].output == {"n": n, "m": n}  # no step of another run mixed in
    assert intact(project_copy / ".texo" / "runs.sqlite")


async def test_one_loop_runs_many_at_once(make_flow: FlowFactory) -> None:
    flow = make_flow(FLOW)
    results = await asyncio.gather(*(flow.arun(n=n) for n in range(40)))
    assert [r.raise_for_status().outputs["n"] for r in results] == list(range(40))


def _wait_until(moment: float) -> None:
    while time.time() < moment:
        time.sleep(0.001)


def _first_writes(folders: list[str], begin: float) -> list[str]:
    """In another program: write to each new history at the same moment as the others."""
    problems = []
    for number, folder in enumerate(folders):
        store = SqliteStore(Path(folder) / ".texo" / "runs.sqlite")
        run_id = f"{multiprocessing.current_process().pid:016x}"
        _wait_until(begin + number * 0.15)
        try:
            store.start(RunRecord(run_id, "t", "f", "running", {}, started=1.0, updated=1.0))
            for step in range(5):
                store.save_node(run_id, NodeRecord(f"n{step}", "completed", output=step))
        except Exception as exc:  # noqa: BLE001 - reported to the test
            problems.append(f"{folder}: {exc!r}")
    return problems


def _runs(flow: str, first: int, begin: float) -> list[tuple[str, Any]]:
    loaded = load(flow, provider=FakeProvider())
    _wait_until(begin)
    return [
        (r.run_id, r.raise_for_status().outputs)
        for n in range(15)
        for r in [loaded.run(n=first + n)]
    ]


def _claims(path: str, run_id: str, begin: float) -> bool:
    store = SqliteStore(Path(path))
    _wait_until(begin)
    return store.claim(run_id, "paused")


@pytest.fixture(scope="module")
def programs() -> Any:
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(PROGRAMS, mp_context=context) as pool:
        # All are up before a test sets its starting moment.
        list(pool.map(time.sleep, [0.5] * PROGRAMS))
        yield pool


def test_programs_make_the_same_history_at_once(programs: Any, tmp_path: Path) -> None:
    folders = [tmp_path / f"p{i}" for i in range(12)]
    for folder in folders:
        folder.mkdir()
    begin = time.time() + 1
    names = [str(f) for f in folders]
    jobs = [programs.submit(_first_writes, names, begin) for _ in range(PROGRAMS)]
    assert [problem for job in jobs for problem in job.result(60)] == []
    for folder in folders:
        store = SqliteStore(folder / ".texo" / "runs.sqlite")
        runs = store.recent()
        assert len(runs) == PROGRAMS
        assert all(len(store.nodes(run.run_id)) == 5 for run in runs)


def test_programs_run_the_same_flow_at_once(
    programs: Any, make_flow: FlowFactory, project_copy: Path
) -> None:
    flow = make_flow(FLOW)
    path = str(project_copy / "workflows" / "t.flow.yaml")
    begin = time.time() + 1
    jobs = [programs.submit(_runs, path, 100 * i, begin) for i in range(PROGRAMS)]
    done = [run for job in jobs for run in job.result(60)]
    assert sorted(outputs["n"] for _, outputs in done) == [
        100 * i + n for i in range(PROGRAMS) for n in range(15)
    ]
    for run_id, outputs in done:
        record = flow.runtime.store.get(run_id)
        assert record is not None
        assert (record.status, record.outputs) == ("completed", outputs)
        assert set(flow.runtime.store.nodes(run_id)) == STEPS
    assert intact(project_copy / ".texo" / "runs.sqlite")


def test_only_one_program_continues_a_run(programs: Any, tmp_path: Path) -> None:
    path = tmp_path / ".texo" / "runs.sqlite"
    store = SqliteStore(path)
    for number in range(10):
        run_id = f"{number:016x}"
        store.start(RunRecord(run_id, "t", "f", "paused", {}, started=1.0, updated=1.0))
        begin = time.time() + 0.2
        jobs = [programs.submit(_claims, str(path), run_id, begin) for _ in range(PROGRAMS)]
        assert sum(job.result(30) for job in jobs) == 1
