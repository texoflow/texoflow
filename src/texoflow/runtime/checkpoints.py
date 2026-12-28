"""Run history and checkpoints in ``.texo/runs.sqlite``.

A row is written after every node, so a crashed or paused run resumes from the last finished
node instead of starting over (and paying again). Values are stored as JSON text only; nothing
is ever unpickled. A run saves through one connection of its own (``held_open``); any other call
opens a short-lived one. So concurrent runs (and other processes such as the Studio) can share the
file safely; WAL mode keeps readers unblocked.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from texoflow.errors import RunError
from texoflow.runtime.values import whole_text

RunStatus = Literal["running", "completed", "paused", "failed", "rejected"]
NodeStatus = Literal["completed", "skipped", "failed", "pending"]
RUN_ID_RE = re.compile(r"[a-f0-9]{16,32}")
DB_NAME = "runs.sqlite"
STALE_AFTER_S = 600.0
"""A run still marked ``running`` with no write for this long is taken to be from a dead process.

A live run refreshes ``updated`` with every step and paid call, and now and then in between,
however long a step or a person takes."""

KEPT_SPEND_S = 2 * 86_400
"""How long the cost of a run that is gone is kept. The daily limit looks back to midnight."""

SPENDING = "agent"
"""In the place of a fingerprint: no run, only what was spent (by an agent on its own, or by a run
that was deleted)."""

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
_SPEND_INDEX = "CREATE INDEX IF NOT EXISTS runs_by_spend ON runs(updated, run_id, cost_usd)"
"""All that the daily limit asks for, twice before every model call. Without it, SQLite reads the
inputs and outputs of every run ever saved to get there."""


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
    """One run as it is saved, without its steps."""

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
    """Where runs are kept. ``SqliteStore`` for real projects, ``MemoryStore`` for one-offs.

    To keep them elsewhere, write a class with these methods and pass it as ``load(store=...)``.
    Secrets are masked before they get here. ``resume`` relies on what was saved, so a method must
    not return before the data is safe.
    """

    def start(self, record: RunRecord) -> None:
        """Save a new run."""
        ...

    def update(self, record: RunRecord) -> None:
        """Replace what is known about a run (its status, outputs, cost and error)."""
        ...

    def save_node(self, run_id: str, node: NodeRecord) -> None:
        """Save a step that ended, in place of an earlier record of the same step."""
        ...

    def get(self, run_id: str) -> RunRecord | None:
        """A run, or None if there is none with this id."""
        ...

    def nodes(self, run_id: str) -> dict[str, NodeRecord]:
        """The saved steps of a run, by step id."""
        ...

    def recent(self, limit: int = 50, *, flow: str | None = None) -> list[RunRecord]:
        """The latest runs, newest first; with ``flow``, only those of that workflow."""
        ...

    def held_open(self) -> AbstractContextManager[None]:
        """Wraps the work of one run, so that a store can keep something open meanwhile."""
        ...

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
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise RunError(
            f"'{str(run_id)[:40]}' is not a run id.",
            "Use the run_id of a RunResult, or an id that texo runs list shows.",
            code="bad_run_id",
        )
    return run_id


def _set_up(conn: sqlite3.Connection) -> None:
    """Settings that SQLite forgets with each connection."""
    conn.execute("PRAGMA foreign_keys = ON")
    # What is deleted or replaced is overwritten in the file as well: a run's steps are saved
    # again when a secret in them becomes known, and somebody may delete a customer's data.
    conn.execute("PRAGMA secure_delete = ON")


@dataclass
class _Held:
    """The connection that one run keeps open and saves through."""

    store: SqliteStore
    conn: sqlite3.Connection
    file: os.stat_result
    thread: int = field(default_factory=threading.get_ident)
    closed: bool = False


_held: ContextVar[_Held | None] = ContextVar("texoflow_history", default=None)
"""Of the run whose code is running now. Tools in threads see it too, but must not use it."""


class SqliteStore:
    """Runs and node results in one SQLite file (created on first use)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._explained():
            held = self._own_connection()
            if held is not None:
                with held:  # one transaction, committed on success
                    yield held
                return
            if not self._ready or not self.path.exists():  # .texo/ may be deleted at any time
                self._create()
            with closing(sqlite3.connect(self.path, timeout=LOCK_WAIT_S)) as conn:
                _set_up(conn)
                with conn:
                    yield conn

    def _own_connection(self) -> sqlite3.Connection | None:
        """The connection of the run that is saving, if its file is still the one at ``path``."""
        held = _held.get()
        if held is None or held.closed or held.store is not self:
            return None
        if held.thread != threading.get_ident():
            return None
        try:
            same = os.path.samestat(held.file, self.path.stat())
        except OSError:  # deleted, or not to be reached: the usual way says what is wrong
            return None
        return held.conn if same else None

    @contextmanager
    def _explained(self) -> Iterator[None]:
        """Problems with the file or the disk as an error that says what to do."""
        try:
            yield
        except (sqlite3.Error, OSError) as exc:
            raise RunError(
                f"The run history {self.path} could not be used: {exc}.",
                "Check that the folder can be written to and the disk has room. If the file is "
                "damaged, delete it and a new one is made. load(..., checkpoints=False) needs "
                "no file.",
                code="history",
            ) from None

    @contextmanager
    def held_open(self) -> Iterator[None]:
        """Keep one connection for a run, so that saving a step does not open the file each time.

        Whenever the last connection closes, SQLite copies its log into the main file and deletes
        the log. Without this, that is after every save: up to half a second on a slow disk, and
        saves run on the event loop, so nothing else moves meanwhile. Now it is once per run.
        """
        with self._connect():
            pass  # makes the file if it is not there
        with self._explained():
            # Any thread may close it: a run that is dropped is cleaned up wherever that happens.
            conn = sqlite3.connect(self.path, timeout=LOCK_WAIT_S, check_same_thread=False)
        with closing(conn):
            with self._explained():
                _set_up(conn)
                # SQLite opens the log at the first read. Reading to the end leaves no transaction.
                conn.execute("SELECT 1 FROM runs LIMIT 1").fetchall()
                held = _Held(self, conn, self.path.stat())
            before = _held.get()
            _held.set(held)
            try:
                yield
            finally:
                held.closed = True
                if _held.get() is held:  # not so for a dropped run that Python cleans up later
                    _held.set(before)

    def _create(self) -> None:
        """Make the folder and the file, for this user only, and keep them out of git."""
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
        if folder.name == ".texo" and not ignore.is_symlink() and not _ignores_all(ignore):
            # Keep it out of git without touching the user's .gitignore.
            ignore.write_text("*\n", encoding="utf-8")
        with contextlib.suppress(FileExistsError):
            # Made here and not by SQLite, so that nobody else can read it even for a moment.
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with contextlib.suppress(OSError):  # one that was there already, or on a shared drive
            folder.chmod(0o700)
            self.path.chmod(0o600)
        give_up = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                with closing(sqlite3.connect(self.path, timeout=LOCK_WAIT_S)) as conn:
                    conn.execute("PRAGMA journal_mode = WAL")
                    conn.executescript(_SCHEMA)
                    # Only for speed: a history that cannot be changed right now works without it.
                    with contextlib.suppress(sqlite3.OperationalError):
                        conn.execute(_SPEND_INDEX)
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
                "UPDATE runs SET status = ?, inputs = ?, outputs = ?, cost_usd = ?, error = ?, "
                "pending = ?, updated = ? WHERE run_id = ? AND fingerprint != ?",
                (
                    record.status,
                    _dump(record.inputs),  # masked again: more secrets are known by now
                    None if record.outputs is None else _dump(record.outputs),
                    record.cost_usd,
                    _error(record.error),
                    None if record.pending is None else _dump(record.pending),
                    time.time(),
                    record.run_id,
                    SPENDING,  # deleted in the meantime: its data must not come back
                ),
            )

    def save_node(self, run_id: str, node: NodeRecord) -> None:
        with self._connect() as conn:
            there = conn.execute(
                "UPDATE runs SET updated = ? WHERE run_id = ? AND fingerprint != ?",
                (time.time(), run_id, SPENDING),
            )
            if not there.rowcount:
                raise RunError(
                    f"Run {run_id} was deleted while it was at work, so it ends here.",
                    "Start a new run.",
                    code="run_deleted",
                )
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
        # Never less than nothing: the file may have come with a cloned project.
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(MAX(cost_usd, 0)), 0) FROM runs"
                " WHERE updated >= ? AND run_id != ?",
                (since, exclude or ""),
            ).fetchone()
        return float(row[0])

    def get(self, run_id: str) -> RunRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT run_id, flow, fingerprint, status, inputs, outputs, cost_usd, error, "
                "pending, started, updated FROM runs WHERE run_id = ? AND fingerprint != ?",
                (run_id, SPENDING),
            ).fetchone()
        return None if row is None else _run_from_row(row)

    def nodes(self, run_id: str) -> dict[str, NodeRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT node_id, status, output, cost_usd, attempts, duration_s, error, meta "
                "FROM nodes WHERE run_id = ? ORDER BY rowid",  # as they ended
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

    def recent(self, limit: int = 50, *, flow: str | None = None) -> list[RunRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, flow, fingerprint, status, inputs, outputs, cost_usd, error, "
                "pending, started, updated FROM runs "
                "WHERE (:flow IS NULL OR flow = :flow) AND fingerprint != :spending "
                "ORDER BY started DESC, rowid DESC LIMIT :limit",
                {"flow": flow, "limit": max(1, min(limit, 1000)), "spending": SPENDING},
            ).fetchall()
        return [_run_from_row(r) for r in rows]

    def ended_before(self, moment: float) -> list[str]:
        """The runs that ended, or whose program died, before ``moment``. Not those that wait."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id FROM runs WHERE updated < ? AND status != 'paused' "
                "AND fingerprint != ? ORDER BY started",
                (moment, SPENDING),
            ).fetchall()
        return [row[0] for row in rows]

    def remove(self, run_ids: Iterable[str]) -> int:
        """Delete runs with everything they saved, and say how many. Runs at work stay.

        What they cost stays as long as the daily limit may ask for it.
        """
        now, removed = time.time(), 0
        with self._connect() as conn:
            for run_id in run_ids:
                emptied = conn.execute(
                    "UPDATE runs SET flow = 'deleted', fingerprint = ?, status = 'completed', "
                    "inputs = '{}', outputs = NULL, error = NULL, pending = NULL "
                    "WHERE run_id = ? AND NOT (status = 'running' AND updated >= ?)",
                    (SPENDING, run_id, now - STALE_AFTER_S),
                )
                if emptied.rowcount:
                    conn.execute("DELETE FROM nodes WHERE run_id = ?", (run_id,))
                    removed += 1
            conn.execute(
                "DELETE FROM runs WHERE fingerprint = ? AND updated < ?",
                (SPENDING, now - KEPT_SPEND_S),
            )
        # Gives the space back, unless another program is using the file.
        with (
            contextlib.suppress(sqlite3.Error),
            closing(sqlite3.connect(self.path, timeout=1.0)) as conn,
        ):
            conn.execute("VACUUM")
        return removed


def _ignores_all(ignore: Path) -> bool:
    return ignore.is_file() and ignore.read_text("utf-8", "replace").strip() == "*"


def _run_from_row(row: tuple[Any, ...]) -> RunRecord:
    """A row of the table ``runs``."""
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
    """Keeps the latest runs in memory only (lost when the process ends). Values are JSON-copied.

    An app that serves requests for weeks must not fill up with old runs: past ``MAX_RUNS``, the
    oldest ones that have ended are dropped. What they cost still counts for the daily limit.
    """

    MAX_RUNS = 500

    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._nodes: dict[str, dict[str, NodeRecord]] = {}
        self._dropped: list[tuple[float, float]] = []
        """When dropped runs that cost something were last active, and what they cost."""
        self._lock = threading.Lock()  # an app may run one workflow from several threads

    def held_open(self) -> AbstractContextManager[None]:
        return nullcontext()

    def start(self, record: RunRecord) -> None:
        with self._lock:
            self._runs[record.run_id] = replace(record, inputs=json.loads(_dump(record.inputs)))
            self._nodes[record.run_id] = {}
            if len(self._runs) > self.MAX_RUNS:
                self._drop_oldest()

    def _drop_oldest(self) -> None:
        """Forget one run that has ended. What it cost still counts for the day."""
        # In the order they were started. Failed and paused runs can still be resumed: they go
        # only when nothing else is left to drop.
        for statuses in ({"completed", "rejected"}, {"failed", "paused"}):
            for run_id, record in self._runs.items():
                if record.status in statuses:
                    del self._runs[run_id], self._nodes[run_id]
                    oldest = time.time() - KEPT_SPEND_S
                    self._dropped = [d for d in self._dropped if d[0] > oldest]
                    if record.cost_usd:
                        self._dropped.append((record.updated, record.cost_usd))
                    return

    def update(self, record: RunRecord) -> None:
        with self._lock:
            started = self._runs[record.run_id].started
            self._runs[record.run_id] = replace(record, started=started, updated=time.time())

    def save_node(self, run_id: str, node: NodeRecord) -> None:
        with self._lock:
            self._nodes[run_id][node.node_id] = replace(node, output=_load(_dump(node.output)))
            self._runs[run_id] = replace(self._runs[run_id], updated=time.time())

    def claim(
        self, run_id: str, expected: RunStatus, *, stale_after_s: float = STALE_AFTER_S
    ) -> bool:
        with self._lock:
            record = self._runs.get(run_id)
            now = time.time()
            if record is None or record.status != expected:
                return False
            if expected == "running" and record.updated >= now - stale_after_s:
                return False
            self._runs[run_id] = replace(record, status="running", updated=now)
            return True

    def save_spend(self, run_id: str, cost_usd: float) -> None:
        with self._lock:
            record = self._runs[run_id]
            self._runs[run_id] = replace(record, cost_usd=cost_usd, updated=time.time())

    def spent_since(self, since: float, *, exclude: str | None = None) -> float:
        with self._lock:
            kept = sum(
                r.cost_usd
                for r in self._runs.values()
                if r.updated >= since and r.run_id != exclude
            )
            return kept + sum(cost for when, cost in self._dropped if when >= since)

    def get(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    def nodes(self, run_id: str) -> dict[str, NodeRecord]:
        with self._lock:
            return {
                node_id: replace(
                    node, output=_load(_dump(node.output)), meta=_load(_dump(node.meta))
                )
                for node_id, node in self._nodes.get(run_id, {}).items()
            }

    def recent(self, limit: int = 50, *, flow: str | None = None) -> list[RunRecord]:
        with self._lock:
            # Latest first already: clocks are coarse, and sorting keeps the order of equal times.
            runs = [r for r in reversed(self._runs.values()) if flow in {None, r.flow}]
            return sorted(runs, key=lambda r: r.started, reverse=True)[:limit]
