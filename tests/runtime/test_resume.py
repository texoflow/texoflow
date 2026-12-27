"""Approvals, pausing and resuming, crash recovery, checkpoints and record/replay."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.runtime.conftest import FlowFactory
from texoflow import load
from texoflow.errors import RunError
from texoflow.providers import ChatRequest, FakeProvider, ProviderError, Recorder, Replayer
from texoflow.runtime.checkpoints import RunRecord
from texoflow.runtime.context import ApprovalRequest, Decision

APPROVAL = """
inputs:
  draft: {type: string}
outputs:
  sent: {type: object, from: $send}
nodes:
  write: {type: transform, set: {text: $inputs.draft}}
  check:
    type: human_approval
    input: $write.text
    message: Send this reply?
  send: {type: transform, set: {sent: $check.value, ok: $check.approved}}
edges:
  - [write, check]
  - [check, send]
"""


def test_run_pauses_at_an_approval_and_resumes(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hello")
    assert paused.status == "paused"
    assert paused.outputs == {}
    (request,) = paused.pending
    assert (request.node, request.message, request.value) == ("check", "Send this reply?", "Hello")
    assert paused.nodes["check"].status == "pending"
    assert "send" not in paused.nodes
    with pytest.raises(RunError, match="is paused for approval at check"):
        paused.raise_for_status()

    done = flow.resume(paused.run_id, approved=True, note="looks fine")
    assert done.status == "completed"
    assert done.outputs == {"sent": {"sent": "Hello", "ok": True}}
    assert done.nodes["check"].output == {"approved": True, "value": "Hello", "note": "looks fine"}


def test_an_answer_with_a_seal_is_for_one_value(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    seen = flow.run(draft="Hello").pending[0]
    other = flow.run(draft="Pay the invoice")
    (waiting,) = flow.waiting(other.run_id)
    assert (waiting.value, waiting.message) == ("Pay the invoice", "Send this reply?")
    assert waiting.seal == other.pending[0].seal
    for wrong in [seen.seal, "", waiting.seal[:8]]:
        with pytest.raises(RunError, match="not for the value"):
            flow.resume(other.run_id, approved=True, seal=wrong)
    assert flow.resume(other.run_id, approved=True, seal=waiting.seal).status == "completed"
    assert flow.waiting(other.run_id) == []


@pytest.mark.parametrize("answer", ["false", "no", 1, None])
def test_only_true_or_false_make_a_decision(make_flow: FlowFactory, answer: Any) -> None:
    with pytest.raises(RunError, match="must be True or False"):
        Decision(approved=answer)
    result = make_flow(APPROVAL).run(
        inputs={"draft": "Hello"}, approve=lambda _: Decision(approved=answer)
    )
    assert result.status == "failed"
    assert "send" not in result.nodes


def test_an_interrupted_rejection_still_means_no(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    run_id = flow.run(draft="Hello").run_id
    assert flow.resume(run_id, approved=False).status == "rejected"
    # As if the process had died between saving the answer and ending the run.
    record = flow.runtime.store.get(run_id)
    assert record is not None
    flow.runtime.store.update(replace(record, status="failed", error="Stopped."))
    again = flow.resume(run_id)
    assert again.status == "rejected"
    assert "send" not in again.nodes


def test_rejection_stops_the_run(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hello")
    stopped = flow.resume(paused.run_id, approved=False)
    assert stopped.status == "rejected"
    assert "send" not in stopped.nodes
    with pytest.raises(RunError, match="already finished"):
        flow.resume(paused.run_id, approved=True)


def test_on_reject_continue(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL.replace("message: Send this reply?", "on_reject: continue"))
    paused = flow.run(draft="Hi")
    done = flow.resume(paused.run_id, approved=False)
    assert done.outputs == {"sent": {"sent": "Hi", "ok": False}}


def test_approve_callback_decides_without_pausing(make_flow: FlowFactory) -> None:
    seen: list[ApprovalRequest] = []

    def approve(request: ApprovalRequest) -> bool:
        seen.append(request)
        return True

    flow = make_flow(APPROVAL)
    result = flow.run(draft="Hi", approve=approve)
    assert result.status == "completed"
    assert seen[0].value == "Hi"


def test_async_approve_callback_with_a_note(make_flow: FlowFactory) -> None:
    async def approve(request: ApprovalRequest) -> Decision:
        await asyncio.sleep(0)
        return Decision(approved=False, note="too rude")

    flow = make_flow(APPROVAL)
    result = flow.run(draft="Hi", approve=approve)
    assert result.status == "rejected"
    assert result.nodes["check"].output["note"] == "too rude"


@pytest.mark.parametrize(("note", "read"), [(None, None), ("", None), ("too rude", "too rude")])
def test_a_note_can_be_read_whether_or_not_there_is_one(
    make_flow: FlowFactory, note: str | None, read: str | None
) -> None:
    flow = make_flow(
        APPROVAL.replace("ok: $check.approved", "ok: $check.approved, note: $check.note")
    )
    waiting = flow.run(draft="Hi").run_id
    done = flow.resume(waiting, approved=True, note=note).raise_for_status()
    assert done.nodes["send"].output["note"] == read
    at_once = flow.run(draft="Hi", approve=lambda _: Decision(approved=True, note=note))
    assert at_once.raise_for_status().nodes["send"].output["note"] == read


def test_an_answer_without_a_note_passes_none_on(make_flow: FlowFactory) -> None:
    """A function that takes only the two others would fail on a third argument."""
    seen: list[Any] = []

    def web_search(approved: bool, value: str) -> dict[str, Any]:
        seen.append((approved, value))
        return {"results": []}

    flow = make_flow(
        """
        nodes:
          ask: {type: human_approval, input: Hello}
          use: {type: tool, tool: web_search, input: $ask}
          say: {type: branch, cases: [{when: $ask.note == null, goto: end}], default: end}
          end: {type: transform, set: {all: $ask}}
        edges: [[ask, use], [use, say], [say, end]]
        """,
        tools={"web_search": web_search},
    )
    done = flow.resume(flow.run().run_id, approved=True).raise_for_status()
    assert seen == [(True, "Hello")]
    assert done.nodes["end"].output == {"all": {"approved": True, "value": "Hello"}}


def test_a_note_can_be_read_in_a_run_that_goes_on_after_a_failure(make_flow: FlowFactory) -> None:
    """The answer then comes from the saved run."""
    flow = make_flow(
        """
        nodes:
          ask: {type: human_approval, input: Hello}
          shaky: {type: llm, model: fast, prompt: Hi}
          end: {type: transform, set: {note: $ask.note}}
        edges: [[ask, shaky], [shaky, end]]
        """,
        provider=FakeProvider([ProviderError("busy"), "ok"]),
    )
    failed = flow.run(approve=lambda _: True)
    assert failed.status == "failed"
    assert flow.resume(failed.run_id).raise_for_status().nodes["end"].output == {"note": None}


@pytest.mark.parametrize("answer", ["yes", 1, None, [True]])
def test_only_true_approves(make_flow: FlowFactory, answer: object) -> None:
    flow = make_flow(APPROVAL)
    result = flow.run(draft="Hi", approve=lambda request: answer)  # type: ignore[arg-type,return-value]  # testing bad callbacks
    assert result.status == "rejected"


def test_resume_refuses_a_different_node(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    with pytest.raises(RunError, match="not waiting for an approval at 'send'"):
        flow.resume(paused.run_id, approved=True, node="send")


def test_resume_refuses_a_changed_flow(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    changed = make_flow(APPROVAL.replace("Send this reply?", "Send it now?"))
    with pytest.raises(RunError, match="different version"):
        changed.resume(paused.run_id, approved=True)


def test_resume_refuses_unknown_and_malformed_run_ids(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    with pytest.raises(RunError, match="no run"):
        flow.resume("0" * 32, approved=True)
    with pytest.raises(RunError, match="is not a run id"):
        flow.resume("../../etc/passwd", approved=True)


def test_resume_needs_a_real_boolean(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    with pytest.raises(RunError, match="True or False"):
        flow.resume(paused.run_id, approved="yes")  # type: ignore[arg-type]  # testing bad input


def test_a_run_cannot_be_resumed_twice_at_once(
    make_flow: FlowFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    store = flow.runtime.store
    # Two resumes read 'paused' at the same moment; only the first claim can succeed.
    assert store.claim(paused.run_id, "paused")
    monkeypatch.setattr(store, "get", lambda run_id, real=store.get: _as_paused(real(run_id)))
    with pytest.raises(RunError, match="being continued somewhere else"):
        flow.resume(paused.run_id, approved=True)


def _as_paused(record: RunRecord | None) -> RunRecord | None:
    return None if record is None else replace(record, status="paused")


def test_other_branches_finish_while_an_approval_waits(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          fan: {type: parallel}
          ask: {type: human_approval}
          after_ask: {type: transform, set: 1}
          other: {type: transform, set: 2}
        edges: [[fan, ask], [ask, after_ask], [fan, other]]
        """
    )
    paused = flow.run()
    assert paused.status == "paused"
    assert paused.nodes["other"].status == "completed"
    assert "after_ask" not in paused.nodes
    done = flow.resume(paused.run_id, approved=True)
    assert done.nodes["after_ask"].status == "completed"


def test_several_waiting_approvals_must_be_named(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          fan: {type: parallel}
          one: {type: human_approval}
          two: {type: human_approval}
        edges: [[fan, one], [fan, two]]
        """
    )
    paused = flow.run()
    assert {p.node for p in paused.pending} == {"one", "two"}
    with pytest.raises(RunError, match="several approvals"):
        flow.resume(paused.run_id, approved=True)
    still = flow.resume(paused.run_id, approved=True, node="one")
    assert still.status == "paused"
    assert [p.node for p in still.pending] == ["two"]
    done = flow.resume(paused.run_id, approved=True)
    assert done.status == "completed"


TWO_STEPS = """
nodes:
  first: {type: llm, model: fast, prompt: First.}
  second: {type: llm, model: fast, prompt: Second.}
edges:
  - [first, second]
"""


def _flaky(request: ChatRequest) -> str | ProviderError:
    if request.messages[-1].content == "Second.":
        return ProviderError("the provider crashed")
    return "first done"


def test_a_failed_run_resumes_without_repeating_finished_nodes(
    make_flow: FlowFactory,
) -> None:
    flow = make_flow(TWO_STEPS, provider=FakeProvider(_flaky, cost_per_call=0.01))
    failed = flow.run()
    assert failed.status == "failed"
    assert failed.nodes["first"].status == "completed"

    healthy = FakeProvider(["second done"], cost_per_call=0.01)
    again = load(flow.path, provider=healthy)  # a new process, the same project
    done = again.resume(failed.run_id)
    assert done.status == "completed"
    assert len(healthy.calls) == 1  # 'first' was not called again (or paid for again)
    assert done.nodes["first"].output == {"text": "first done"}
    assert done.cost_usd == pytest.approx(0.02)  # the earlier spending still counts


def test_an_interrupted_run_resumes_from_its_checkpoint(make_flow: FlowFactory) -> None:
    flow = make_flow(TWO_STEPS, provider=FakeProvider(_flaky))
    failed = flow.run()
    db = flow.project.root / ".texo" / "runs.sqlite"
    with (
        closing(sqlite3.connect(db)) as conn,
        conn,
    ):  # what a killed process leaves behind, long ago
        conn.execute(
            "UPDATE runs SET status = 'running', updated = 0 WHERE run_id = ?", (failed.run_id,)
        )
        conn.execute("DELETE FROM nodes WHERE node_id = 'second'")
    healthy = FakeProvider(["second done"])
    done = load(flow.path, provider=healthy).resume(failed.run_id)
    assert done.status == "completed"
    assert len(healthy.calls) == 1


def test_a_run_that_may_still_be_running_cannot_be_taken_over(make_flow: FlowFactory) -> None:
    flow = make_flow(TWO_STEPS, provider=FakeProvider(_flaky))
    failed = flow.run()
    db = flow.project.root / ".texo" / "runs.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:  # another process is working on it right now
        conn.execute(
            "UPDATE runs SET status = 'running', updated = ? WHERE run_id = ?",
            (time.time(), failed.run_id),
        )
    with pytest.raises(RunError, match="still running"):
        flow.resume(failed.run_id)


def test_spend_is_saved_as_it_happens(make_flow: FlowFactory) -> None:
    seen: list[float] = []
    holder: dict[str, Any] = {}

    def answer(request: ChatRequest) -> str:
        if request.messages[-1].content == "Second.":
            # Mid-run, as a crash would find it: the first call's cost is already saved.
            store = holder["flow"].runtime.store
            seen.append(store.recent(1)[0].cost_usd)
        return "ok"

    flow = make_flow(TWO_STEPS, provider=FakeProvider(answer, cost_per_call=0.25))
    holder["flow"] = flow
    assert flow.run().cost_usd == pytest.approx(0.5)
    assert seen == [pytest.approx(0.25)]


def test_resume_without_approved_on_a_paused_run_pauses_again(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    again = flow.resume(paused.run_id)
    assert again.status == "paused"


def test_approved_on_a_failed_run_is_refused(make_flow: FlowFactory) -> None:
    flow = make_flow(TWO_STEPS, provider=FakeProvider(_flaky))
    failed = flow.run()
    with pytest.raises(RunError, match="not waiting for an approval"):
        flow.resume(failed.run_id, approved=True)


def test_checkpoints_hold_json_only(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)
    paused = flow.run(draft="Hi")
    db = flow.project.root / ".texo" / "runs.sqlite"
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT output, meta FROM nodes WHERE run_id = ?", (paused.run_id,)
        ).fetchall()
        inputs = conn.execute("SELECT inputs FROM runs").fetchone()[0]
    for output, meta in rows:
        json.loads(output)
        json.loads(meta)
    assert json.loads(inputs) == {"draft": "Hi"}
    assert (flow.project.root / ".texo" / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_concurrent_runs_keep_separate_checkpoints(make_flow: FlowFactory) -> None:
    fake = FakeProvider(lambda r: "ok", delay_s=0.01)
    flow = make_flow(TWO_STEPS, provider=fake)

    async def many() -> list[str]:
        results = await asyncio.gather(*(flow.arun() for _ in range(8)))
        return [r.run_id for r in results if r.status == "completed"]

    ids = asyncio.run(many())
    assert len(set(ids)) == 8
    with ThreadPoolExecutor(max_workers=4) as pool:
        threaded = list(pool.map(lambda _: flow.run().status, range(8)))
    assert threaded == ["completed"] * 8
    assert len(flow.history(limit=50)) == 16
    for run_id in ids:
        assert set(flow.runtime.store.nodes(run_id)) == {"first", "second"}


def test_saving_a_step_does_not_wait_for_a_clean_up(make_flow: FlowFactory) -> None:
    """SQLite tidies its log away when the last connection closes: slow, so once per run."""
    logs: list[bool] = []
    flow = make_flow(APPROVAL, on_event=lambda _: logs.append(log.is_file()))
    log = flow.project.root / ".texo" / "runs.sqlite-wal"
    paused = flow.run(draft="Hello")
    assert len(logs) > 3
    assert all(logs)
    assert not log.exists()  # nothing stays open after the run

    logs.clear()
    assert flow.resume(paused.run_id, approved=True).status == "completed"
    assert logs
    assert all(logs)
    assert not log.exists()


def test_memory_store_when_checkpoints_are_off(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL, checkpoints=False)
    paused = flow.run(draft="Hi")
    assert not (flow.project.root / ".texo").exists()
    assert flow.resume(paused.run_id, approved=True).status == "completed"


def test_record_then_replay(make_flow: FlowFactory, tmp_path: Path) -> None:
    recording = tmp_path / "recordings" / "t.json"
    live = FakeProvider(["first done", "second done"])
    recorded = make_flow(TWO_STEPS, provider=Recorder(live, recording)).run()
    assert recorded.status == "completed"
    assert json.loads(recording.read_text(encoding="utf-8"))["version"] == 1

    replayer = Replayer(recording)
    replayed = make_flow(TWO_STEPS, provider=replayer).run()
    assert replayed.nodes["second"].output == recorded.nodes["second"].output
    assert len(replayer.calls) == 2

    changed = make_flow(TWO_STEPS.replace("Second.", "Second again."), provider=replayer)
    result = changed.run()
    assert result.status == "failed"
    assert "No recorded response" in (result.error or "")


def test_run_inside_an_event_loop_points_to_arun(make_flow: FlowFactory) -> None:
    flow = make_flow(APPROVAL)

    async def inside() -> None:
        with pytest.raises(RunError, match=r"await flow\.arun"):
            flow.run(draft="x")

    asyncio.run(inside())
