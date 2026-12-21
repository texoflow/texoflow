"""Starting, approving, stopping and reading runs from the Studio."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.studio.conftest import (
    TICKET,
    TO_APPROVAL,
    MakeStudio,
    Studio,
    wait_for_run,
)
from texoflow import load
from texoflow.providers import FakeProvider
from texoflow.studio import runs as studio_runs


def _start(studio: Studio, inputs: dict | None = None) -> str:
    answer = studio.send(
        "POST", "/api/runs", {"flow": "support_triage", "inputs": inputs or TICKET}
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["run_id"]


def test_a_run_pauses_shows_the_value_and_continues_when_approved(triage: Studio) -> None:
    run_id = _start(triage)
    paused = wait_for_run(triage, run_id, "paused")
    assert paused["nodes"]["classify"]["output"]["category"] == "billing"
    waiting = paused["pending"][0]
    assert waiting["node"] == "approve"
    assert waiting["value"] == TO_APPROVAL[1]["reply"]

    answer = triage.send(
        "POST", f"/api/runs/{run_id}/resume", {"node": "approve", "approved": True}
    )
    assert answer.json() == {"run_id": run_id}
    done = wait_for_run(triage, run_id, "completed")
    assert done["outputs"] == {"reply": TO_APPROVAL[1]["reply"]}

    twice = triage.send("POST", f"/api/runs/{run_id}/resume", {"node": "approve", "approved": True})
    assert twice.status_code == 400
    assert "already finished" in twice.json()["error"]["message"]


def test_a_run_paused_in_the_terminal_can_be_answered_in_the_studio(
    make_studio: MakeStudio, triage_root: Path
) -> None:
    flow = load(
        triage_root / "workflows" / "support_triage.flow.yaml", provider=FakeProvider(TO_APPROVAL)
    )
    run_id = flow.run(**TICKET).run_id
    studio = make_studio(root=triage_root)
    recent = studio.get("/api/flows/support_triage/runs").json()
    assert [(r["run_id"], r["status"]) for r in recent] == [(run_id, "paused")]
    shown = studio.get(f"/api/runs/{run_id}").json()
    assert shown["pending"][0]["value"] == TO_APPROVAL[1]["reply"]
    studio.send("POST", f"/api/runs/{run_id}/resume", {"node": "approve", "approved": False})
    assert wait_for_run(studio, run_id, "rejected")["outputs"] == {}


@pytest.mark.parametrize(
    "body",
    [{"approved": True}, {"node": "approve"}, {"node": "approve", "approved": "true"},
     {"node": "approve", "approved": 1}],
)  # fmt: skip
def test_only_a_clear_answer_to_a_named_step_counts(triage: Studio, body: dict) -> None:
    run_id = _start(triage)
    wait_for_run(triage, run_id, "paused")
    assert triage.send("POST", f"/api/runs/{run_id}/resume", body).status_code == 400
    assert triage.get(f"/api/runs/{run_id}").json()["status"] == "paused"


@pytest.mark.parametrize("inputs", [{}, {"ticket": 5}, {"ticket": "x", "extra": 1}])
def test_bad_inputs_are_refused_before_anything_runs(triage: Studio, inputs: dict) -> None:
    answer = triage.send("POST", "/api/runs", {"flow": "support_triage", "inputs": inputs})
    assert answer.status_code == 400
    assert answer.json()["error"]["fix"]
    assert triage.provider.calls == []
    assert triage.get("/api/flows/support_triage/runs").json() == []


def test_a_flow_with_problems_does_not_run(triage: Studio) -> None:
    path = triage.root / "workflows" / "support_triage.flow.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("model: fast", "model: nope", 1))
    answer = triage.send("POST", "/api/runs", {"flow": "support_triage", "inputs": TICKET})
    assert answer.status_code == 400
    assert answer.json()["error"]["diagnostics"][0]["line"]


def test_a_failed_step_is_reported_and_the_run_can_continue(
    make_studio: MakeStudio, triage_root: Path
) -> None:
    studio = make_studio([TO_APPROVAL[0]], triage_root)
    run_id = _start(studio)
    failed = wait_for_run(studio, run_id, "failed")
    assert "no scripted response" in failed["error"]
    assert failed["nodes"]["route"]["status"] == "failed"
    studio.provider._queue.append(TO_APPROVAL[1])
    assert studio.send("POST", f"/api/runs/{run_id}/resume").status_code == 200
    wait_for_run(studio, run_id, "paused")
    assert len(studio.provider.calls) == 3  # the finished step was not paid for again


def test_a_run_can_be_stopped(triage: Studio) -> None:
    triage.provider.delay_s = 30
    run_id = _start(triage)
    assert triage.get(f"/api/runs/{run_id}").json()["active"] is True
    started = time.monotonic()
    stopped = triage.send("POST", f"/api/runs/{run_id}/stop").json()
    assert time.monotonic() - started < 10
    assert (stopped["status"], stopped["error"]) == ("failed", studio_runs.STOPPED)
    assert stopped["active"] is False
    again = triage.send("POST", f"/api/runs/{run_id}/stop")
    assert again.status_code == 404


def test_closing_the_studio_leaves_no_run_marked_running(
    make_studio: MakeStudio, triage_root: Path
) -> None:
    studio = make_studio(root=triage_root)
    studio.provider.delay_s = 30
    run_id = _start(studio)
    studio.client.__exit__(None, None, None)
    studio.client.__enter__()
    assert studio.get(f"/api/runs/{run_id}").json()["status"] == "failed"


def test_too_many_runs_at_once_are_refused(triage: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(studio_runs, "MAX_ACTIVE", 1)
    triage.provider.delay_s = 30
    _start(triage)
    answer = triage.send("POST", "/api/runs", {"flow": "support_triage", "inputs": TICKET})
    assert answer.status_code == 400
    assert "already in progress" in answer.json()["error"]["message"]


def test_a_crash_inside_a_run_is_saved_without_its_text(
    triage: Studio, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def crash(*args: object, **kwargs: object) -> None:
        raise ValueError("sk-planted-secret-value")

    monkeypatch.setattr("texoflow.runtime.executor.Executor.graph", crash)
    run_id = _start(triage)
    failed = wait_for_run(triage, run_id, "failed")
    assert "ValueError" in failed["error"]
    assert "planted" not in str(failed) + caplog.text


@pytest.mark.parametrize("run_id", ["0" * 32, "not-a-run", "..%2f"])
def test_unknown_runs(studio: Studio, run_id: str) -> None:
    assert studio.get(f"/api/runs/{run_id}").status_code in {400, 404}
    assert not (studio.root / ".texo").exists()  # looking creates nothing


def test_runs_are_found_when_the_file_and_flow_names_differ(triage: Studio) -> None:
    folder = triage.root / "workflows"
    (folder / "support_triage.flow.yaml").rename(folder / "inbox.flow.yaml")
    answer = triage.send("POST", "/api/runs", {"flow": "inbox", "inputs": TICKET})
    run_id = answer.json()["run_id"]
    wait_for_run(triage, run_id, "paused")
    assert triage.get("/api/flows/inbox/runs").json()[0]["run_id"] == run_id
    triage.send("POST", f"/api/runs/{run_id}/resume", {"node": "approve", "approved": True})
    wait_for_run(triage, run_id, "completed")
