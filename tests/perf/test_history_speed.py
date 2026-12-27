"""Saving steps and the daily limit cost the same however long the run history is."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from texoflow import RunResult, Workflow
from texoflow.runtime.checkpoints import SqliteStore


def chain(steps: int) -> str:
    """A workflow whose steps follow each other."""
    lines = ["inputs: {n: {type: integer}}", "nodes:"]
    lines += [f"  s{i}: {{type: transform, set: {{n: $inputs.n}}}}" for i in range(steps)]
    lines += ["edges:", *(f"  - [s{i}, s{i + 1}]" for i in range(steps - 1))]
    return "\n".join(lines) + "\n"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every time the history file is opened."""
    calls: list[Path] = []
    connect = sqlite3.connect

    def counted(path: Path, **options: Any) -> sqlite3.Connection:
        calls.append(path)
        return connect(path, **options)

    monkeypatch.setattr(sqlite3, "connect", counted)
    return calls


def run_and_count(flow: Workflow, opened: list[Path]) -> tuple[RunResult, int]:
    flow.run(n=0)  # makes the file
    opened.clear()
    return flow.run(n=1).raise_for_status(), len(opened)


def test_a_run_saves_all_its_steps_through_one_connection(
    make_flow: FlowFactory, opened: list[Path]
) -> None:
    _, few = run_and_count(make_flow(chain(3), "few"), opened)
    result, many = run_and_count(make_flow(chain(30), "many"), opened)
    assert few == many
    assert len(result.nodes) == 30


def test_a_history_that_was_replaced_is_not_written_through_the_old_file(
    make_flow: FlowFactory, opened: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = make_flow(chain(5))
    monkeypatch.setattr(os.path, "samestat", lambda a, b: False)
    result, count = run_and_count(flow, opened)
    assert count > 5  # opened again for every step
    assert set(flow.runtime.store.nodes(result.run_id)) == {f"s{i}" for i in range(5)}


def test_a_step_may_read_the_history_from_a_thread(make_flow: FlowFactory) -> None:
    holder: dict[str, Any] = {}

    def look() -> dict[str, Any]:  # a plain function: it runs in a thread of its own
        store = holder["flow"].runtime.store
        (run,) = store.recent(1)
        return {"results": [run.status, *store.nodes(run.run_id)]}

    text = """
        nodes: {a: {type: transform, set: {n: 1}}, b: {type: tool, tool: web_search}}
        edges: [[a, b]]
    """
    flow = holder["flow"] = make_flow(text, tools={"web_search": look})
    result = flow.run().raise_for_status()
    assert result.nodes["b"].output == {"results": ["running", "a"]}


def test_the_daily_limit_does_not_read_every_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "runs.sqlite"
    SqliteStore(path).recent()
    asked: list[str] = []
    connect = sqlite3.connect

    def listening(*args: Any, **options: Any) -> sqlite3.Connection:
        conn = connect(*args, **options)
        conn.set_trace_callback(asked.append)
        return conn

    with closing(connect(path)) as conn:
        conn.execute("DROP INDEX runs_by_spend")  # as versions before 0.2 leave the file
    monkeypatch.setattr(sqlite3, "connect", listening)
    assert SqliteStore(path).spent_since(0) == 0
    (query,) = [text for text in asked if "SUM(" in text]
    with closing(connect(path)) as conn:
        plan = conn.execute("EXPLAIN QUERY PLAN " + query).fetchall()
    # Everything it needs is in the index: the runs, with all their inputs and outputs, stay unread.
    assert "USING COVERING INDEX runs_by_spend" in plan[0][-1]
