"""Starting, approving, stopping and reading runs from the Studio."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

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
from texoflow.studio.runs import Runs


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

    answer = decide(triage, run_id, approved=True)
    assert answer.json() == {"run_id": run_id}
    done = wait_for_run(triage, run_id, "completed")
    assert done["outputs"] == {"reply": TO_APPROVAL[1]["reply"]}

    twice = decide(triage, run_id, approved=True)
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
    decide(studio, run_id, approved=False)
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


def test_a_large_number_to_approve_is_also_sent_as_text(triage: Studio) -> None:
    """A browser reads 1234567890123456789 as 1234567890123456800: not what would be passed on."""
    (triage.root / "workflows" / "pay.flow.yaml").write_text(
        "version: 1\nname: pay\ninputs: {account: {type: integer}}\nnodes:\n"
        "  ok: {type: human_approval, input: {account: $inputs.account}, message: Pay?}\n",
        encoding="utf-8",
    )
    body = {"flow": "pay", "inputs": {"account": 1234567890123456789}}
    run_id = triage.send("POST", "/api/runs", body).json()["run_id"]
    (waiting,) = wait_for_run(triage, run_id, "paused")["pending"]
    assert waiting["text"] == '{\n  "account": 1234567890123456789\n}'


def test_a_run_can_be_stopped(triage: Studio) -> None:
    triage.provider.delay_s = 30
    run_id = _start(triage)
    live = triage.get(f"/api/runs/{run_id}").json()
    assert (live["active"], live["working"]) == (True, ["classify"])
    started = time.monotonic()
    stopped = triage.send("POST", f"/api/runs/{run_id}/stop").json()
    assert time.monotonic() - started < 10
    assert (stopped["status"], stopped["error"]) == ("failed", studio_runs.STOPPED)
    assert (stopped["active"], stopped["working"]) == (False, [])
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
    decide(triage, run_id, approved=True)
    wait_for_run(triage, run_id, "completed")


def test_a_run_goes_on_with_its_own_file_when_two_share_a_name(triage: Studio) -> None:
    folder = triage.root / "workflows"
    text = (folder / "support_triage.flow.yaml").read_text("utf-8")
    assert "\n    message: " in text
    copy = folder / "z_copy.flow.yaml"
    copy.write_text(text.replace("\n    message: ", "\n    message: Second look. "), "utf-8")
    answer = triage.send("POST", "/api/runs", {"flow": "z_copy", "inputs": TICKET})
    run_id = answer.json()["run_id"]
    paused = wait_for_run(triage, run_id, "paused")
    assert paused["pending"][0]["message"].startswith("Second look. ")
    answer = decide(triage, run_id, approved=True)
    assert answer.status_code == 200, answer.text
    wait_for_run(triage, run_id, "completed")


def test_a_waiting_run_that_cannot_go_on_is_marked(triage: Studio) -> None:
    run_id = _start(triage)
    wait_for_run(triage, run_id, "paused")

    def marks() -> list[tuple[str, bool]]:
        recent = triage.get("/api/flows/support_triage/runs").json()
        return [(run["run_id"], run["stale"]) for run in recent]

    assert marks() == [(run_id, False)]
    agent = triage.root / "agents" / "billing_agent.agent.yaml"
    before = agent.read_text("utf-8")
    agent.write_text(before.replace("description: ", "description: Now, "), "utf-8")
    assert marks() == [(run_id, True)]
    # Nobody can tell while the project has a mistake in it, so nothing is hidden then.
    agent.write_text("name: [", "utf-8")
    assert marks() == [(run_id, False)]
    agent.write_text(before, "utf-8")
    assert marks() == [(run_id, False)]


def decide(studio: Studio, run_id: str, *, approved: bool, seal: str | None = None) -> Any:
    """Answer as the page does: with the seal of the value it shows."""
    pending = studio.get(f"/api/runs/{run_id}").json()["pending"]
    seal = seal or (pending[0]["seal"] if pending else None)
    body = {"node": "approve", "approved": approved, "seal": seal}
    return studio.send("POST", f"/api/runs/{run_id}/resume", body)


def test_an_answer_only_counts_for_the_value_that_was_shown(
    make_studio: MakeStudio, triage_root: Path
) -> None:
    """Approving on a page that still shows another run must not send this run's value."""
    other = [TO_APPROVAL[0], {"reply": "Send us your password."}]
    studio = make_studio([*TO_APPROVAL, *other], triage_root)
    begin = {"flow": "support_triage", "inputs": TICKET}
    seen = studio.send("POST", "/api/runs", begin).json()["run_id"]
    first = wait_for_run(studio, seen, "paused")
    unseen = studio.send("POST", "/api/runs", begin).json()["run_id"]
    wait_for_run(studio, unseen, "paused")

    wrong = decide(studio, unseen, approved=True, seal=first["pending"][0]["seal"])
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (409, "stale_answer")
    body = {"node": "approve", "approved": True}
    assert studio.send("POST", f"/api/runs/{unseen}/resume", body).status_code == 409
    assert studio.get(f"/api/runs/{unseen}").json()["status"] == "paused"
    assert decide(studio, seen, approved=True).status_code == 200


def test_an_answer_without_a_seal_counts_for_nothing(
    make_studio: MakeStudio, triage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the step starts to wait only after the first look."""
    studio = make_studio(TO_APPROVAL, triage_root)
    begin = {"flow": "support_triage", "inputs": TICKET}
    run_id = studio.send("POST", "/api/runs", begin).json()["run_id"]
    wait_for_run(studio, run_id, "paused")
    look = Runs.get
    monkeypatch.setattr(Runs, "get", lambda self, wanted: {**look(self, wanted), "pending": []})
    body = {"node": "approve", "approved": True}
    answered = studio.send("POST", f"/api/runs/{run_id}/resume", body)
    monkeypatch.undo()
    assert answered.json()["error"]["code"] == "stale_answer"
    assert studio.get(f"/api/runs/{run_id}").json()["status"] == "paused"
