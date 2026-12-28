"""Flows, agents, layouts and templates over the JSON API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.studio.conftest import MakeStudio, Studio
from texoflow.studio.workspace import Workspace


def test_the_project_overview_names_no_secret(studio: Studio) -> None:
    overview = studio.get("/api/project").json()
    assert overview["name"] == "fixture"
    assert {"alias": "fast", "target": "openai:gpt-4.1-mini"} in overview["models"]
    search = next(t for t in overview["tools"] if t["name"] == "web_search")
    assert (search["untrusted"], search["outbound"]) == (True, True)
    assert "secret" not in json.dumps(overview)


def test_a_broken_texo_toml_is_shown_not_hidden(studio: Studio) -> None:
    (studio.root / "texo.toml").write_text("[models\n", encoding="utf-8")
    overview = studio.get("/api/project").json()
    assert "not valid TOML" in overview["diagnostics"][0]["message"]
    assert overview["diagnostics"][0]["file"] == "texo.toml"
    flow = studio.get("/api/flows/support_triage").json()
    assert flow["spec"] is not None
    assert "not valid TOML" in flow["diagnostics"][-1]["message"]


def test_flows_are_listed_with_their_problems(studio: Studio) -> None:
    (studio.root / "workflows" / "broken.flow.yaml").write_text("version: 1\n", encoding="utf-8")
    flows = {f["name"]: f for f in studio.get("/api/flows").json()}
    assert flows["support_triage"]["steps"] == 3
    assert flows["support_triage"]["problem"] is None
    assert flows["broken"]["problem"]


def test_a_flow_opens_with_its_spec_and_line_numbers(studio: Studio) -> None:
    path = studio.root / "workflows" / "support_triage.flow.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("[classify, route]", "[classify, rout]"),
        encoding="utf-8",
    )
    flow = studio.get("/api/flows/support_triage").json()
    assert flow["file"] == "workflows/support_triage.flow.yaml"
    assert flow["spec"]["nodes"]["approve"]["type"] == "human_approval"
    problem = next(d for d in flow["diagnostics"] if "rout" in d["message"])
    assert problem["severity"] == "error"
    assert problem["line"] > 1
    assert problem["fix"]


def test_an_unreadable_flow_still_opens(studio: Studio) -> None:
    path = studio.root / "workflows" / "support_triage.flow.yaml"
    path.write_text("nodes: [\n", encoding="utf-8")
    flow = studio.get("/api/flows/support_triage").json()
    assert flow["spec"] is None
    assert flow["diagnostics"]


@pytest.mark.parametrize("path", ["/api/flows/nope", "/api/agents/nope", "/api/schema/nope"])
def test_unknown_names_are_404_with_a_fix(studio: Studio, path: str) -> None:
    answer = studio.get(path)
    assert answer.status_code == 404
    assert answer.json()["error"]["fix"]


def test_saving_keeps_comments_and_needs_the_current_revision(studio: Studio) -> None:
    path = studio.root / "workflows" / "support_triage.flow.yaml"
    before = path.read_text(encoding="utf-8")
    flow = studio.get("/api/flows/support_triage").json()
    spec = flow["spec"]
    body = {"spec": spec, "revision": flow["revision"]}

    unchanged = studio.send("PUT", "/api/flows/support_triage", body)
    assert unchanged.status_code == 200
    assert path.read_text(encoding="utf-8") == before

    spec["description"] = "Changed in the Studio."
    saved = studio.send("PUT", "/api/flows/support_triage", body).json()
    text = path.read_text(encoding="utf-8")
    assert "Changed in the Studio." in text
    assert "# alias defined in texo.toml" in text
    assert saved["revision"] != flow["revision"]

    stale = studio.send("PUT", "/api/flows/support_triage", body)
    assert stale.status_code == 409
    assert "changed on disk" in stale.json()["error"]["message"]


def test_a_change_during_the_save_is_not_lost(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An editor can save the file while the Studio still checks its own version."""
    path = studio.root / "workflows" / "support_triage.flow.yaml"
    flow = studio.get("/api/flows/support_triage").json()
    flow["spec"]["description"] = "Changed in the Studio."
    check = Workspace._check_text

    def slow_check(*arguments: Any) -> None:
        check(*arguments)
        path.write_text("# by hand\n" + path.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr(Workspace, "_check_text", staticmethod(slow_check))
    body = {"spec": flow["spec"], "revision": flow["revision"]}
    answer = studio.send("PUT", "/api/flows/support_triage", body)
    assert answer.status_code == 409
    assert path.read_text(encoding="utf-8").startswith("# by hand\n")


def test_a_draft_with_problems_can_be_saved_but_not_an_invalid_file(studio: Studio) -> None:
    flow = studio.get("/api/flows/support_triage").json()
    spec = flow["spec"]
    spec["nodes"]["classify"]["model"] = "unknown_alias"
    draft = studio.send(
        "PUT", "/api/flows/support_triage", {"spec": spec, "revision": flow["revision"]}
    ).json()
    assert any("unknown_alias" in d["message"] for d in draft["diagnostics"])

    path = studio.root / "workflows" / "support_triage.flow.yaml"
    text = path.read_text(encoding="utf-8")
    spec["nodes"]["classify"]["type"] = "python"
    refused = studio.send(
        "PUT", "/api/flows/support_triage", {"spec": spec, "revision": draft["revision"]}
    )
    assert refused.status_code == 400
    assert path.read_text(encoding="utf-8") == text


def test_creating_a_flow_and_an_agent(studio: Studio) -> None:
    spec = {"version": 1, "name": "fresh", "nodes": {"ask": {"type": "human_approval"}}}
    body = {"spec": spec, "revision": None}
    assert studio.send("PUT", "/api/flows/fresh", body).status_code == 200
    assert (studio.root / "workflows" / "fresh.flow.yaml").is_file()
    for taken in ("fresh", "FRESH"):
        again = studio.send("PUT", f"/api/flows/{taken}", body)
        assert again.status_code == 409

    agent = {
        "version": 1, "id": "editor", "name": "Editor", "description": "Edits.",
        "task": "Edit.", "model": "fast",
    }  # fmt: skip
    body = {"spec": agent, "revision": None}
    assert studio.send("PUT", "/api/agents/editor", body).status_code == 200
    mismatch = studio.send("PUT", "/api/agents/other", body)
    assert mismatch.status_code == 400
    assert "does not match the file name" in mismatch.json()["error"]["message"]
    assert not (studio.root / "agents" / "other.agent.yaml").exists()


@pytest.mark.parametrize("name", ["nul", "class", "a.b", "-x", "a b", "x" * 80])
def test_new_files_need_safe_names(studio: Studio, name: str) -> None:
    spec = {"version": 1, "name": "x", "nodes": {"ask": {"type": "human_approval"}}}
    before = sorted(p.name for p in (studio.root / "workflows").iterdir())
    answer = studio.send("PUT", f"/api/flows/{name}", {"spec": spec, "revision": None})
    assert answer.status_code == 400
    assert sorted(p.name for p in (studio.root / "workflows").iterdir()) == before


def test_layouts_are_saved_apart_from_the_flow(studio: Studio) -> None:
    layout = {"positions": {"classify": {"x": 10, "y": 20.5}}}
    saved = studio.send("PUT", "/api/flows/support_triage/layout", {"layout": layout})
    assert saved.status_code == 200
    flow = studio.get("/api/flows/support_triage").json()
    assert flow["layout"]["positions"]["classify"] == {"x": 10, "y": 20.5}
    bad = {"layout": {"positions": {"classify": {"x": "left", "y": 0}}}}
    assert studio.send("PUT", "/api/flows/support_triage/layout", bad).status_code == 400

    (studio.root / "workflows" / "support_triage.layout.json").write_text("{", encoding="utf-8")
    flow = studio.get("/api/flows/support_triage").json()
    assert flow["layout"]["positions"] == {}
    assert flow["diagnostics"][0]["severity"] == "warning"


def test_agents_say_where_they_are_used(studio: Studio) -> None:
    (studio.root / "agents" / "broken.agent.yaml").write_text("version: 1\n", encoding="utf-8")
    agents = {a["id"]: a for a in studio.get("/api/agents").json()}
    assert agents["billing_agent"]["used_in"] == ["support_triage"]
    assert agents["critic"]["used_in"] == ["review_loop"]  # inside a loop
    assert agents["broken"]["spec"] is None
    assert agents["broken"]["diagnostics"]
    assert studio.get("/api/agents/critic").json()["spec"]["id"] == "critic"


def test_a_template_can_be_drawn_before_it_is_added(studio: Studio) -> None:
    shown = {t["name"]: t for t in studio.get("/api/templates").json()}
    triage = shown["support_triage"]
    assert triage["nodes"]["route"]["agents"] == ["billing_agent", "tech_agent"]
    assert triage["edges"] == [["classify", "route"], ["route", "approve"]]
    assert triage["colors"] == {"billing_agent": "teal", "tech_agent": "saffron"}
    # Only the icons that files name; the Studio finds the others from the agents' names.
    assert triage["icons"] == {}
    assert shown["contract_review"]["icons"] == {"contract_summariser": "note"}
    assert set(shown["review_loop"]["nodes"]["review"]["nodes"]) == {"draft_writer", "draft_critic"}
    # A single step has no edges, and a workflow without agents has no colours.
    assert (shown["hello"]["edges"], shown["hello"]["colors"]) == ([], {})


def test_templates_are_added_without_overwriting(studio: Studio) -> None:
    names = {t["name"] for t in studio.get("/api/templates").json()}
    assert {"hello", "support_triage"} <= names
    mine = studio.root / "workflows" / "support_triage.flow.yaml"
    text = mine.read_text(encoding="utf-8")
    added = studio.send("POST", "/api/templates/support_triage").json()
    assert "workflows/support_triage.flow.yaml" in added["kept"]
    assert mine.read_text(encoding="utf-8") == text
    assert studio.send("POST", "/api/templates/hello").json()["flow"] == "hello"
    assert (studio.root / "workflows" / "hello.flow.yaml").is_file()
    assert studio.send("POST", "/api/templates/..").status_code in {404, 405}


def test_links_out_of_the_project_are_not_followed(studio: Studio, tmp_path: Path) -> None:
    outside = tmp_path / "outside.flow.yaml"
    outside.write_text("version: 1\nname: outside\n", encoding="utf-8")
    try:
        (studio.root / "workflows" / "linked.flow.yaml").symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links need extra rights on Windows")
    assert "linked" not in {f["name"] for f in studio.get("/api/flows").json()}
    assert studio.get("/api/flows/linked").status_code == 404


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ("{", "not valid JSON"),
        ("[1]", "not a JSON object"),
        ('{"spec": {}}', "revision"),
        ('{"spec": {}, "revision": null, "path": "C:/x"}', "path"),
        ('{"spec": ' + '{"a":' * 80 + "1" + "}" * 80 + ', "revision": null}', "nested"),
        ('{"a":' * 100_000 + "1" + "}" * 100_000, ""),
        ('{"spec": "' + "x" * 1_100_000 + '"}', "larger"),
    ],
)
def test_bad_requests_say_what_is_wrong(studio: Studio, body: str, says: str) -> None:
    answer = studio.client.put(
        "/s/test-token/api/flows/fresh",
        content=body,
        headers={"origin": "http://127.0.0.1:4747", "content-type": "application/json"},
    )
    assert answer.status_code == 400
    assert says in answer.json()["error"]["message"]


def test_unexpected_errors_show_only_their_type(
    studio: Studio, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(self: object) -> None:
        raise ValueError("sk-planted-secret-value")

    monkeypatch.setattr("texoflow.studio.workspace.Workspace.flows", fail)
    answer = studio.get("/api/flows")
    assert answer.status_code == 500
    assert "ValueError" in answer.text
    assert "planted" not in answer.text + caplog.text


def test_schemas_drive_the_forms(studio: Studio) -> None:
    assert studio.get("/api/schema/agent").json()["properties"]["task"]


def test_an_empty_folder_opens(make_studio: MakeStudio, tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    (root / "texo.toml").write_text("", encoding="utf-8")
    studio = make_studio(root=root)
    assert studio.get("/api/flows").json() == []
    assert studio.get("/api/agents").json() == []
    assert [p.name for p in root.iterdir()] == ["texo.toml"]  # looking changes nothing


def test_the_wizard_asks_and_advises_offline(studio: Studio) -> None:
    questions = studio.get("/api/advice").json()
    assert [q["id"] for q in questions] == ["goal", "data", "budget"]
    answers = {q["id"]: q["options"][0]["value"] for q in questions}
    advice = studio.send("POST", "/api/advice", {"answers": answers}).json()
    assert advice["template"] == "support_triage"
    refused = studio.send("POST", "/api/advice", {"answers": {"goal": "sort"}})
    assert refused.status_code == 400
    assert "Answer 'data' with one of" in refused.json()["error"]["fix"]
