"""Spending limits per run and per day, checked before each provider call."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import FlowFactory
from texoflow.errors import BudgetError
from texoflow.providers import FakeProvider
from texoflow.runtime.budget import Budget, daily, day_start
from texoflow.runtime.checkpoints import MemoryStore, RunRecord, SqliteStore

FLOW = """
nodes:
  a: {type: llm, model: fast, prompt: One.}
  b: {type: llm, model: fast, prompt: Two.}
edges:
  - [a, b]
"""


def set_limits(
    project: Path, *, per_run: float | None = None, per_day: float | None = None
) -> None:
    toml = project / "texo.toml"
    text = toml.read_text(encoding="utf-8")
    head, _, _ = text.partition("[limits]")
    lines = ["[limits]"]
    if per_run is not None:
        lines.append(f"max_cost_usd_per_run = {per_run}")
    if per_day is not None:
        lines.append(f"max_cost_usd_per_day = {per_day}")
    toml.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


def priced() -> FakeProvider:
    """Every answer costs $0.40."""
    return FakeProvider(lambda request: "ok", cost_per_call=0.40)


def past_run(store: SqliteStore | MemoryStore, run_id: str, cost: float, at: float) -> None:
    """A finished run last active at ``at`` (save_spend would stamp it as active now)."""
    store.start(
        RunRecord(run_id, "earlier", "f", "completed", {}, cost_usd=cost, started=at, updated=at)
    )
    if isinstance(store, SqliteStore):  # its start() records no cost
        store.save_spend(run_id, cost)


def test_day_start_is_local_midnight() -> None:
    noon = datetime(2026, 12, 20, 12, 30, tzinfo=UTC).astimezone().timestamp()
    start = datetime.fromtimestamp(day_start(noon), tz=UTC).astimezone()
    assert (start.hour, start.minute, start.second) == (0, 0, 0)
    assert 0 <= noon - day_start(noon) < 24 * 3600


def test_daily_budget_counts_other_runs() -> None:
    others = 4.0
    today = daily(5.0, lambda: others)
    assert today is not None
    run = Budget(max_cost_usd=10.0, parent=today)
    run.reserve(0)
    run.add(0.5)
    run.reserve(0)  # 4.5 of 5
    run.add(0.5)
    with pytest.raises(BudgetError) as info:
        run.reserve(0, "n")
    assert info.value.message == (
        "The cost limit for today in this project ($5.0000) is reached: $5.0000 spent."
    )
    assert "max_cost_usd_per_day" in info.value.fix


def test_no_daily_limit_means_no_daily_budget() -> None:
    assert daily(None, lambda: 1e9) is None


@pytest.mark.parametrize("make_store", [MemoryStore, "sqlite"])
def test_spent_since_sums_recent_runs(make_store: object, tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "runs.sqlite") if make_store == "sqlite" else MemoryStore()
    now = time.time()
    past_run(store, "a" * 32, 1.25, now)
    past_run(store, "b" * 32, 2.0, now)
    assert store.spent_since(now - 60) == pytest.approx(3.25)
    assert store.spent_since(now - 60, exclude="a" * 32) == pytest.approx(2.0)
    assert store.spent_since(now + 3600) == 0


def test_a_flow_stops_when_the_day_is_used_up(make_flow: FlowFactory, project_copy: Path) -> None:
    set_limits(project_copy, per_day=1.0)
    store = MemoryStore()
    past_run(store, "c" * 32, 0.95, time.time())
    fake = priced()
    result = make_flow(FLOW, provider=fake, store=store).run()
    # 0.95 + 0.40 crosses $1.00 after 'a'.
    assert result.status == "failed"
    assert "The cost limit for today in this project ($1.0000) is reached" in (result.error or "")
    assert len(fake.calls) == 1  # the second call was never made


def test_yesterdays_runs_do_not_count(make_flow: FlowFactory, project_copy: Path) -> None:
    set_limits(project_copy, per_day=1.0)
    store = MemoryStore()
    past_run(store, "d" * 32, 50.0, day_start() - 3600)
    result = make_flow(FLOW, provider=priced(), store=store).run()
    assert result.status == "completed"


def test_the_run_limit_still_applies(make_flow: FlowFactory, project_copy: Path) -> None:
    set_limits(project_copy, per_run=0.3, per_day=100.0)
    fake = priced()
    result = make_flow(FLOW, provider=fake).run()
    assert result.status == "failed"
    assert "The cost limit for this run of 't'" in (result.error or "")
    assert len(fake.calls) == 1


def test_daily_spend_is_shared_through_the_project_store(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    """Two runs in a row (separate loads, same project) add up against the day."""
    set_limits(project_copy, per_day=1.0)
    first = make_flow(FLOW, provider=priced()).run()  # 2 x $0.40
    assert first.status == "completed"
    second = make_flow(FLOW, provider=priced(), name="t2").run()  # $0.80 + $0.40 crosses
    assert second.status == "failed"
    assert "today in this project" in (second.error or "")
