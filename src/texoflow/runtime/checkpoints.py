"""Run history and checkpoints in ``.texo/runs.sqlite``.

A row is written after every node, so a crashed or paused run resumes from the last finished
node instead of starting over (and paying again). Values are stored as JSON text only; nothing
is ever unpickled. Each call opens a short-lived connection, so concurrent runs (and other
processes such as the Studio) can share the file safely; WAL mode keeps readers unblocked. A run
also holds one idle connection (``held_open``), which makes those short ones fast.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from texoflow.errors import RunError
from texoflow.runtime.values import whole_text

RunStatus = Literal["running", "completed", "paused", "failed", "rejected"]
NodeStatus = Literal["completed", "skipped", "failed", "pending"]
RUN_ID_RE = re.compile(r"^[a-f0-9]{16,32}$")
DB_NAME = "runs.sqlite"
STALE_AFTER_S = 600.0
"""A run still marked ``running`` with no write for this long is taken to be from a dead process.

Every node result and every paid model call refreshes ``updated``, so a live run never looks
stale unless one step runs for this long without calling a model."""

LOCK_WAIT_S = 30.0
"""How long to wait for another program that is writing to the same history."""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    flow TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    inputs TEXT NOT NULL,
    outputs TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    error TEXT,
    pending TEXT,
    started REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    node_id TEXT NOT NULL,
    status TEXT NOT NULL,
    output TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    error TEXT,
    meta TEXT,
    PRIMARY KEY (run_id, node_id)
);
CREATE INDEX IF NOT EXISTS runs_by_time ON runs(started);
"""


@dataclass
class NodeRecord:
    """What one node did in one run."""

    node_id: str
    status: NodeStatus
    output: Any = None
    cost_usd: float = 0.0
    attempts: int = 0
    duration_s: float = 0.0
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunRecord:
    run_id: str
    flow: str
    fingerprint: str
    status: RunStatus
    inputs: dict[str, Any]
    outputs: dict[str, Any] | None = None
    cost_usd: float = 0.0
    error: str | None = None
    pending: list[dict[str, Any]] | None = None
    """For a paused run: the approvals it waits for (``node`` and ``message`` each)."""
    started: float = 0.0
    updated: float = 0.0


class RunStore(Protocol):
    """Where runs are kept. ``SqliteStore`` for real projects, ``MemoryStore`` for one-offs."""

    def held_open(self) -> AbstractContextManager[None]:
        """Wraps the work of one run, so that a store can keep something open meanwhile."""
        ...

    def start(self, record: RunRecord) -> None: ...
    def update(self, record: RunRecord) -> None: ...
    def save_node(self, run_id: str, node: NodeRecord) -> None: ...
    def get(self, run_id: str) -> RunRecord | None: ...
    def nodes(self, run_id: str) -> dict[str, NodeRecord]: ...
    def recent(self, limit: int = 50) -> list[RunRecord]: ...
    def save_spend(self, run_id: str, cost_usd: float) -> None:
        """Record what the run has spent so far (and that it is still alive)."""
        ...

    def spent_since(self, since: float, *, exclude: str | None = None) -> float:
        """What runs active since ``since`` (a timestamp) have spent, ``exclude`` left out."""
        ...

    def claim(self, run_id: str, expected: RunStatus, *, stale_after_s: float = ...) -> bool:
        """Mark a run as running again if it is still ``expected`` (one resume at a time).

        A ``running`` run is only claimed once it has been quiet for ``stale_after_s``.
        """
        ...


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _error(text: str | None) -> str | None:
    """An error may quote text that is no real text; the history must take it all the same."""
    return None if text is None else whole_text(text)


def check_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
        raise RunError(
            f"'{str(run_id)[:40]}' is not a run id.",
            "Use the run_id of a RunResult, or the id after 'run' that texo run prints.",
            code="bad_run_id",
        )
    return run_id


class SqliteStore:
    """Runs and node results in one SQLite file (created on first use)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if not self._ready:
            self._create()
        with closing(sqlite3.connect(self.path, timeout=LOCK_WAIT_S)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:  # one transaction, committed on success
                yield conn

    @contextmanager
    def held_open(self) -> Iterator[None]:
        """Hold one idle connection, so that saving a step does not wait for the disk each time.

        Whenever the last connection closes, SQLite copies its log into the main file and deletes
        the log. Without this, that is after every save: up to half a second on a slow disk, and
        saves run on the event loop, so nothing else moves meanwhile. Now it is once per run.
        """
        if not self._ready:
            self._create()
        # Any thread may close it: a run that is dropped is cleaned up wherever that happens.
        with closing(
            sqlite3.connect(self.path, timeout=LOCK_WAIT_S, check_same_thread=False)
        ) as conn:
            # SQLite opens the log at the first read. Reading to the end leaves no transaction open.
            conn.execute("SELECT 1 FROM runs LIMIT 1").fetchall()
            yield

    def _create(self) -> None:
        folder = self.path.parent
        real = os.path.normcase(folder.parent.resolve() / folder.name)
        if os.path.normcase(folder.resolve()) != real or self.path.is_symlink():
            # A shared project could point it at a folder that is committed or synced.
            raise RunError(
                f"{folder.name}/ is a link, and run history (inputs and results) is not written "
                "through links.",
                f"Delete the link {folder}; a normal folder is made on the next run.",
                code="path_outside",
            )
        # Run history holds inputs and results: readable by this user only (on POSIX).
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        ignore = folder / ".gitignore"
        if folder.name == ".texo" and not ignore.exists() and not ignore.is_symlink():
            # Keep it out of git without touching the user's .gitignore.
            ignore.write_text("*\n", encoding="utf-8")
        with contextlib.suppress(FileExistsError):
            # Made here and not by SQLite, so that nobody else can read it even for a moment.
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        give_up = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                with closing(sqlite3.connect(self.path, timeout=LOCK_WAIT_S)) as conn:
                    conn.execute("PRAGMA journal_mode = WAL")
                    conn.executescript(_SCHEMA)
                break
            except sqlite3.OperationalError as exc:
                # SQLite does not wait for its lock while it changes the journal mode, so another
                # program making the same file at this moment shows up as an error here.
                if "locked" not in str(exc) or time.monotonic() > give_up:
                    raise
                time.sleep(0.02)
        self._ready = True

    def start(self, record: RunRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (run_id, flow, fingerprint, status, inputs, started, updated) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.run_id,
                    record.flow,
                    record.fingerprint,
                    record.status,
                    _dump(record.inputs),
                    record.started,
                    record.updated,
                ),
            )

    def update(self, record: RunRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, outputs = ?, cost_usd = ?, error = ?, pending = ?, "
                "updated = ? WHERE run_id = ?",
                (
                    record.status,
                    None if record.outputs is None else _dump(record.outputs),
                    record.cost_usd,
                    _error(record.error),
                    None if record.pending is None else _dump(record.pending),
                    time.time(),
                    record.run_id,
                ),
            )

    def save_node(self, run_id: str, node: NodeRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO nodes (run_id, node_id, status, output, cost_usd, "
                "attempts, duration_s, error, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    node.node_id,
                    node.status,
                    _dump(node.output),
                    node.cost_usd,
                    node.attempts,
                    node.duration_s,
                    _error(node.error),
                    _dump(node.meta),
                ),
            )
            conn.execute("UPDATE runs SET updated = ? WHERE run_id = ?", (time.time(), run_id))

    def claim(
        self, run_id: str, expected: RunStatus, *, stale_after_s: float = STALE_AFTER_S
    ) -> bool:
        now = time.time()
        # A live 'running' run keeps 'updated' fresh, so only a quiet one matches. The update
        # itself refreshes 'updated', so of two simultaneous claims only the first can match.
        quiet_since = now - stale_after_s if expected == "running" else now + 1
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE runs SET status = 'running', updated = ? "
                "WHERE run_id = ? AND status = ? AND updated < ?",
                (now, run_id, expected, quiet_since),
            )
            return cursor.rowcount == 1

    def save_spend(self, run_id: str, cost_usd: float) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET cost_usd = ?, updated = ? WHERE run_id = ?",
                (cost_usd, time.time(), run_id),
            )

    def spent_since(self, since: float, *, exclude: str | None = None) -> float:
        # A run active today counts in full, even if it began yesterday: it errs on the safe side.
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM runs WHERE updated >= ? AND run_id != ?",
                (since, exclude or ""),
            ).fetchone()
        return float(row[0])

    def get(self, run_id: str) -> RunRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT run_id, flow, fingerprint, status, inputs, outputs, cost_usd, error, "
                "pending, started, updated FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return None if row is None else _run_from_row(row)

    def nodes(self, run_id: str) -> dict[str, NodeRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT node_id, status, output, cost_usd, attempts, duration_s, error, meta "
                "FROM nodes WHERE run_id = ?",
                (run_id,),
            ).fetchall()
        return {
            row[0]: NodeRecord(
                node_id=row[0],
                status=row[1],
                output=_load(row[2]),
                cost_usd=row[3],
                attempts=row[4],
                duration_s=row[5],
                error=row[6],
                meta=_load(row[7]) or {},
            )
            for row in rows
        }

    def recent(self, limit: int = 50) -> list[RunRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, flow, fingerprint, status, inputs, outputs, cost_usd, error, "
                "pending, started, updated FROM runs ORDER BY started DESC LIMIT ?",
                (max(1, min(limit, 1000)),),
            ).fetchall()
        return [_run_from_row(r) for r in rows]


def _run_from_row(row: tuple[Any, ...]) -> RunRecord:
    return RunRecord(
        run_id=row[0],
        flow=row[1],
        fingerprint=row[2],
        status=row[3],
        inputs=_load(row[4]),
        outputs=_load(row[5]),
        cost_usd=row[6],
        error=row[7],
        pending=_load(row[8]),
        started=row[9],
        updated=row[10],
    )


class MemoryStore:
    """Keeps runs in memory only (lost when the process ends). Values are JSON-copied."""

    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._nodes: dict[str, dict[str, NodeRecord]] = {}

    def held_open(self) -> AbstractContextManager[None]:
        return nullcontext()

    def start(self, record: RunRecord) -> None:
        self._runs[record.run_id] = replace(record, inputs=json.loads(_dump(record.inputs)))
        self._nodes[record.run_id] = {}

    def update(self, record: RunRecord) -> None:
        self._runs[record.run_id] = replace(record, updated=time.time())

    def save_node(self, run_id: str, node: NodeRecord) -> None:
        self._nodes[run_id][node.node_id] = replace(node, output=_load(_dump(node.output)))
        self._runs[run_id] = replace(self._runs[run_id], updated=time.time())

    def claim(
        self, run_id: str, expected: RunStatus, *, stale_after_s: float = STALE_AFTER_S
    ) -> bool:
        record = self._runs.get(run_id)
        now = time.time()
        if record is None or record.status != expected:
            return False
        if expected == "running" and record.updated >= now - stale_after_s:
            return False
        self._runs[run_id] = replace(record, status="running", updated=now)
        return True

    def save_spend(self, run_id: str, cost_usd: float) -> None:
        record = self._runs[run_id]
        self._runs[run_id] = replace(record, cost_usd=cost_usd, updated=time.time())

    def spent_since(self, since: float, *, exclude: str | None = None) -> float:
        return sum(
            r.cost_usd for r in self._runs.values() if r.updated >= since and r.run_id != exclude
        )

    def get(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    def nodes(self, run_id: str) -> dict[str, NodeRecord]:
        return dict(self._nodes.get(run_id, {}))

    def recent(self, limit: int = 50) -> list[RunRecord]:
        runs = sorted(self._runs.values(), key=lambda r: r.started, reverse=True)
        return runs[:limit]
