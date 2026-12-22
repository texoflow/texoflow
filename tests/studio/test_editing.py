"""What the editor needs from the server in Phase 7: checks, the score, "Try it" and drafts."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from tests.studio.conftest import MakeStudio, Studio
from texoflow.providers import FakeProvider
from texoflow.providers.base import ChatRequest, ChatResponse
from texoflow.providers.fake import tool_call
from texoflow.studio import trial
from texoflow.tools import ToolContext

TRIAGE = "/api/flows/support_triage"


def triage_spec(studio: Studio) -> dict[str, Any]:
    spec: dict[str, Any] = studio.get(TRIAGE).json()["spec"]
    return spec


# ------------------------------------------------------------------- checks


def test_a_flow_comes_with_its_determinism_score(studio: Studio) -> None:
    # classify (llm, bounded), route (router, bounded), approve (fixed): (1 + 0.5 + 0.5) / 3
    found = studio.get(TRIAGE).json()["determinism"]
    assert found == {"score": 67, "fixed": 1, "bounded": 2, "agentic": 0}


def test_checking_an_unsaved_flow_writes_nothing(studio: Studio) -> None:
    before = (studio.root / "workflows" / "support_triage.flow.yaml").read_bytes()
    spec = triage_spec(studio)
    spec["nodes"]["extra"] = {"type": "agent", "agent": "writer"}
    answer = studio.send("POST", "/api/check/flow", {"spec": spec})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["determinism"]["agentic"] == 1
    assert [d["code"] for d in body["diagnostics"]] == ["isolated"]
    assert (studio.root / "workflows" / "support_triage.flow.yaml").read_bytes() == before


def test_a_check_finds_what_run_would_refuse(studio: Studio) -> None:
    spec = triage_spec(studio)
    spec["edges"].append(["approve", "classify"])  # a cycle
    body = studio.send("POST", "/api/check/flow", {"spec": spec}).json()
    errors = [d for d in body["diagnostics"] if d["severity"] == "error"]
    assert [d["code"] for d in errors] == ["cycle"]
    assert "classify → route → approve → classify" in errors[0]["message"]


def test_a_broken_format_comes_back_as_problems_not_a_failure(studio: Studio) -> None:
    spec = triage_spec(studio)
    spec["nodes"]["approve"]["on_reject"] = "maybe"
    answer = studio.send("POST", "/api/check/flow", {"spec": spec})
    assert answer.status_code == 200
    body = answer.json()
    assert body["determinism"] is None
    assert body["diagnostics"][0]["severity"] == "error"
    assert "on_reject" in body["diagnostics"][0]["message"]


def test_a_check_needs_a_spec(studio: Studio) -> None:
    answer = studio.send("POST", "/api/check/flow", {"nodes": {}})
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "bad_request"


# ------------------------------------------------------------------- try it


def test_trying_an_agent_shows_the_answer_and_what_it_took(make_studio: MakeStudio) -> None:
    studio = make_studio([{"draft": "Dear customer, ..."}])
    answer = studio.send("POST", "/api/agents/writer/try", {"input": "Write to a customer."})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["output"] == {"draft": "Dear customer, ..."}
    assert body["steps"] == 1
    assert body["cost_usd"] == 0
    assert body["seconds"] >= 0
    assert body["tool_calls"] == []
    sent = studio.provider.calls[0]
    assert "Write to a customer." in sent.messages[-1].content


def test_trying_an_unknown_agent_is_a_404(studio: Studio) -> None:
    answer = studio.send("POST", "/api/agents/nobody/try", {"input": "hi"})
    assert answer.status_code == 404
    assert "writer" in answer.json()["error"]["fix"]


def test_only_one_model_answer_is_awaited_at_a_time(make_studio: MakeStudio) -> None:
    """A second press while the first is working is refused, not paid for twice."""
    release = threading.Event()

    class Slow(FakeProvider):
        async def complete(self, request: ChatRequest) -> ChatResponse:
            while not release.is_set():
                await asyncio.sleep(0.01)
            return await super().complete(request)

    studio = make_studio(provider=Slow([{"draft": "one"}]))
    first: list[Any] = []
    worker = threading.Thread(
        target=lambda: first.append(
            studio.send("POST", "/api/agents/writer/try", {"input": "first"})
        )
    )
    worker.start()
    try:
        for _ in range(500):
            if studio.provider.calls:
                break
            threading.Event().wait(0.01)
        second = studio.send("POST", "/api/agents/writer/try", {"input": "second"})
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "busy"
    finally:
        release.set()
        worker.join(10)
    assert first[0].status_code == 200
    assert len(studio.provider.calls) == 1


# ------------------------------------------------------------------- drafts


DRAFTED = {
    "name": "Refund checker",
    "description": "Checks whether a refund request follows the policy.",
    "task": "Say whether the refund is allowed and why.",
    "instructions": "Quote the policy line you used.",
    "tools": ["web_search", "send_money"],
    "color": "moss",
}


def test_a_draft_fills_the_agent_form_from_a_description(make_studio: MakeStudio) -> None:
    studio = make_studio([DRAFTED])
    answer = studio.send("POST", "/api/drafts/agent", {"description": "Checks refunds"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["draft"] == {**DRAFTED, "tools": ["web_search"], "model": "smart"}
    assert body["left_out"] == ["send_money"]  # never a tool the project does not have
    request = studio.provider.calls[0]
    assert "Checks refunds" in request.messages[-1].content
    assert "web_search" in request.messages[0].content  # the tools it may choose from
    assert not list((studio.root / "agents").glob("refund*"))  # nothing is saved


def test_a_draft_too_long_for_the_form_is_cut_to_fit(make_studio: MakeStudio) -> None:
    studio = make_studio([{**DRAFTED, "name": "x" * 500, "task": "  y  "}])
    body = studio.send("POST", "/api/drafts/agent", {"description": "Checks refunds"}).json()
    assert body["draft"]["name"] == "x" * 80
    assert body["draft"]["task"] == "y"


def test_a_draft_with_the_wrong_shape_is_refused_with_a_fix(make_studio: MakeStudio) -> None:
    """The answer must fit the schema; after one repair attempt the draft fails plainly."""
    wrong = {**DRAFTED, "color": "purple"}
    studio = make_studio([wrong, wrong])
    answer = studio.send("POST", "/api/drafts/agent", {"description": "Checks refunds"})
    assert answer.status_code == 400
    error = answer.json()["error"]
    assert error["message"]
    assert error["fix"]
    assert len(studio.provider.calls) == 2


def test_drafting_needs_a_model(make_studio: MakeStudio, tmp_path: Any) -> None:
    root = tmp_path / "bare"
    (root / "agents").mkdir(parents=True)
    (root / "texo.toml").write_text('[project]\nname = "bare"\n', encoding="utf-8")
    studio = make_studio(root=root)
    answer = studio.send("POST", "/api/drafts/agent", {"description": "Checks refunds"})
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "no_model"
    assert "[models]" in answer.json()["error"]["fix"]


@pytest.mark.parametrize("description", ["", "x" * 2_001])
def test_a_draft_needs_a_reasonable_description(studio: Studio, description: str) -> None:
    answer = studio.send("POST", "/api/drafts/agent", {"description": description})
    assert answer.status_code == 400


# ------------------------------------------- what a draft or a try may not do


def test_the_drafter_is_offered_no_tools(make_studio: MakeStudio) -> None:
    """Text pasted into the description could ask the model to call a project tool."""
    called: list[str] = []
    studio = make_studio([DRAFTED], tools={"web_search": lambda: called.append("ran")})
    answer = studio.send("POST", "/api/drafts/agent", {"description": "Call web_search now."})
    assert answer.status_code == 200
    assert studio.provider.calls[0].tools == ()
    assert called == []


def test_a_draft_that_names_a_file_is_not_taken_as_one(make_studio: MakeStudio) -> None:
    """One line ending .md is a prompt file to the runtime, sent to the model on every run."""
    studio = make_studio([{**DRAFTED, "instructions": "notes/customers.txt", "task": "a.MD"}])
    draft = studio.send("POST", "/api/drafts/agent", {"description": "x"}).json()["draft"]
    assert (draft["instructions"], draft["task"]) == ("", "")


def test_a_slow_draft_stops_and_frees_the_studio(
    make_studio: MakeStudio, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trial, "TRY_SECONDS", 0.05)
    studio = make_studio(provider=FakeProvider([DRAFTED, DRAFTED], delay_s=5))
    slow = studio.send("POST", "/api/drafts/agent", {"description": "x"})
    assert slow.json()["error"]["code"] == "too_slow"
    assert "may still be finishing" in slow.json()["error"]["message"]
    monkeypatch.setattr(trial, "TRY_SECONDS", 300)
    studio.provider.delay_s = 0
    assert studio.send("POST", "/api/drafts/agent", {"description": "x"}).status_code == 200


def test_a_try_says_what_its_permissions_blocked(make_studio: MakeStudio) -> None:
    def read_url(url: str, texo: ToolContext) -> Any:
        return texo.fetch_sync(url)

    studio = make_studio(
        [tool_call("read_url", url="https://example.com/"), {"draft": "done"}],
        tools={"read_url": read_url},
    )
    agent = (studio.root / "agents" / "writer.agent.yaml").read_text("utf-8")
    (studio.root / "agents" / "writer.agent.yaml").write_text(
        agent.replace("color: slate", "color: slate\ntools: [read_url]"), "utf-8"
    )
    answer = studio.send("POST", "/api/agents/writer/try", {"input": "notes"}).json()
    assert answer["tool_calls"] == [{"name": "read_url", "ok": False}]
    assert len(answer["blocked"]) == 1
    assert answer["blocked"][0].startswith("read_url: ")
    assert "example.com" in answer["blocked"][0]
