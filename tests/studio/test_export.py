"""Export over the JSON API: what is shown is what is written, and nothing else."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from tests.studio.conftest import Studio
from texoflow import load
from texoflow.export.file import export_workflow
from texoflow.export.targets import TARGETS

ROUTE = "/api/flows/support_triage/export/openai"
FILE = "support_triage_openai.py"


def answer_to(shown: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """What the page sends when a person accepts the file it shows."""
    file = shown["file"]
    codes = [loss["code"] for loss in file["losses"]]
    return {"revision": file["revision"], "accepted": codes, **changes}


def change_the_flow(root: Path, old: str, new: str) -> None:
    path = root / "workflows" / "support_triage.flow.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_targets_are_listed(studio: Studio) -> None:
    listed = studio.get("/api/project").json()["export_targets"]
    assert [target["name"] for target in listed] == list(TARGETS)
    assert listed[0]["title"] == "OpenAI SDK"


def test_the_preview_shows_everything_and_writes_nothing(studio: Studio) -> None:
    shown = studio.get(ROUTE).json()
    file = shown["file"]
    expected = export_workflow(
        load(studio.root / "workflows" / "support_triage.flow.yaml", checkpoints=False), "openai"
    )
    assert file["text"] == expected.text
    assert file["path"] == FILE
    assert file["replaces"] is False
    assert file["commands"][-1] == f"python {FILE} --ticket ..."
    assert file["environment"] == [
        {
            "name": "OPENAI_API_KEY",
            "purpose": "the key for api.openai.com (the models of 'openai')",
        }
    ]
    assert {"history", "limits", "pause"} <= {loss["code"] for loss in file["losses"]}
    assert all(loss["title"] and loss["detail"] for loss in file["losses"])
    assert shown["problems"] == []
    assert not (studio.root / FILE).exists()
    assert str(studio.root) not in file["text"]


def test_what_was_shown_is_written(studio: Studio) -> None:
    shown = studio.get(ROUTE).json()
    answer = studio.send("POST", ROUTE, answer_to(shown))
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": FILE}
    text = (studio.root / FILE).read_text(encoding="utf-8")
    assert text == shown["file"]["text"]
    ast.parse(text)


def test_an_exported_file_is_replaced_only_when_asked(studio: Studio) -> None:
    body = answer_to(studio.get(ROUTE).json())
    assert studio.send("POST", ROUTE, body).status_code == 200
    file = studio.root / FILE
    mine = file.read_text(encoding="utf-8") + "\n# mine\n"
    file.write_text(mine, encoding="utf-8")

    shown = studio.get(ROUTE).json()
    assert shown["file"]["replaces"] is True
    assert shown["problems"] == []
    refused = studio.send("POST", ROUTE, answer_to(shown))
    assert refused.status_code == 409
    assert "is there already" in refused.json()["error"]["message"]
    assert file.read_text(encoding="utf-8") == mine

    assert studio.send("POST", ROUTE, answer_to(shown, replace=True)).status_code == 200
    assert file.read_text(encoding="utf-8") == shown["file"]["text"]


def test_a_file_of_ones_own_is_never_replaced(studio: Studio) -> None:
    file = studio.root / FILE
    file.write_text("print('mine')\n", encoding="utf-8")
    shown = studio.get(ROUTE).json()
    [problem] = shown["problems"]
    assert "was not written by an export" in problem["message"]
    assert problem["fix"]
    assert shown["file"]["replaces"] is False
    assert shown["file"]["text"]  # it can still be read and copied
    for replace in (False, True):
        refused = studio.send("POST", ROUTE, answer_to(shown, replace=replace))
        assert refused.status_code == 409
        assert "was not written by an export" in refused.json()["error"]["message"]
    assert file.read_text(encoding="utf-8") == "print('mine')\n"


def test_an_answer_counts_only_for_what_was_shown(studio: Studio) -> None:
    shown = studio.get(ROUTE).json()
    accepted = answer_to(shown)["accepted"]
    for changed in (
        {"accepted": accepted[1:]},
        {"accepted": []},
        {"accepted": [*accepted, "other"]},
        {"revision": "0" * 64},
    ):
        refused = studio.send("POST", ROUTE, answer_to(shown, **changed))
        assert refused.status_code == 409, changed
        assert "Nothing was written" in refused.json()["error"]["message"]

    # The workflow changes while the page still shows the old file: first its text, then also
    # what it leaves out.
    change_the_flow(studio.root, "description: ", "description: New. ")
    assert studio.send("POST", ROUTE, answer_to(shown)).status_code == 409
    change_the_flow(studio.root, "limits: {", "limits: {max_steps: 9, ")
    newer = studio.get(ROUTE).json()
    assert len(newer["file"]["losses"]) == len(accepted) + 1
    old_list = answer_to(newer, accepted=accepted)
    assert studio.send("POST", ROUTE, old_list).status_code == 409
    assert not (studio.root / FILE).exists()
    assert studio.send("POST", ROUTE, answer_to(newer)).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"revision": "x"},
        {"revision": "x", "accepted": "history"},
        {"revision": "x", "accepted": [], "replace": "yes"},
        {"revision": "x", "accepted": [], "path": "../elsewhere.py"},
        {"revision": "x" * 65, "accepted": []},
    ],
)
def test_an_answer_that_is_not_one(studio: Studio, body: dict[str, Any]) -> None:
    refused = studio.send("POST", ROUTE, body)
    assert refused.status_code == 400
    assert refused.json()["error"]["fix"]
    assert not (studio.root / FILE).exists()


def test_reasons_come_with_their_step(studio: Studio) -> None:
    config = studio.root / "texo.toml"
    text = config.read_text(encoding="utf-8")
    text = text.replace('kind = "openai_compat"', 'kind = "anthropic"', 1)
    config.write_text(text, encoding="utf-8")
    shown = studio.get(ROUTE).json()
    assert shown["file"] is None
    [problem] = shown["problems"]
    assert "classify" in problem["message"]
    assert problem["severity"] == "error"
    assert problem["fix"]
    refused = studio.send("POST", ROUTE, {"revision": "x", "accepted": []})
    assert refused.status_code == 400
    assert refused.json()["error"]["message"] == problem["message"]

    # A workflow that cannot run cannot be exported either, for the same reasons.
    change_the_flow(studio.root, "[classify, route]", "[classify, rout]")
    shown = studio.get(ROUTE).json()
    assert shown["file"] is None
    assert any("rout" in problem["message"] for problem in shown["problems"])


def test_it_starts_with_the_sdk_that_fits(studio: Studio) -> None:
    fitting = ROUTE.replace("openai", "fitting")
    assert studio.get(fitting).json() == studio.get(ROUTE).json()
    assert studio.get(ROUTE).json()["target"] == "openai"
    config = studio.root / "texo.toml"
    text = config.read_text(encoding="utf-8")
    text = text.replace('kind = "openai_compat"', 'kind = "anthropic"', 1)
    config.write_text(text, encoding="utf-8")
    shown = studio.get(fitting).json()
    assert shown["target"] == "anthropic"
    assert studio.send("POST", fitting, answer_to(shown)).json() == {
        "path": "support_triage_anthropic.py"
    }
    # A file that cannot be read has no models that could decide it.
    (studio.root / "workflows" / "support_triage.flow.yaml").write_text("nodes: [", "utf-8")
    broken = studio.get(fitting).json()
    assert broken["target"] is None
    assert broken["problems"]


def test_a_module_next_to_it_is_in_the_way(studio: Studio) -> None:
    (studio.root / "json.py").write_text("", encoding="utf-8")
    shown = studio.get(ROUTE).json()
    [problem] = shown["problems"]
    assert "'json.py' lies next to the file" in problem["message"]
    assert "Rename that file" in problem["fix"]
    refused = studio.send("POST", ROUTE, answer_to(shown))
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == problem["message"]
    assert not (studio.root / FILE).exists()


@pytest.mark.parametrize("path", ["support_triage/export/cobol", "nope/export/openai"])
def test_unknown_names(studio: Studio, path: str) -> None:
    for answer in (
        studio.get(f"/api/flows/{path}"),
        studio.send("POST", f"/api/flows/{path}", {"revision": "x", "accepted": []}),
    ):
        assert answer.status_code == 404
        assert answer.json()["error"]["fix"]


def test_the_routes_are_guarded_like_the_others(studio: Studio) -> None:
    body = answer_to(studio.get(ROUTE).json())
    for token in ("", "/s/wrong"):
        assert studio.client.get(f"{token}{ROUTE}").status_code == 403
        origin = {"origin": "http://127.0.0.1:4747"}
        answer = studio.client.post(f"{token}{ROUTE}", json=body, headers=origin)
        assert answer.status_code == 403
    elsewhere = {"origin": "https://evil.example.net"}
    assert studio.send("POST", ROUTE, body, headers=elsewhere).status_code == 403
    assert (
        studio.send("POST", ROUTE, body, headers={"content-type": "text/plain"}).status_code >= 400
    )
    assert not (studio.root / FILE).exists()


def test_a_link_never_leads_the_file_out_of_the_project(studio: Studio) -> None:
    outside = studio.root.parent / "outside.py"
    outside.write_text('"""Written by Texo Flow 0"""\n', encoding="utf-8")
    try:
        (studio.root / FILE).symlink_to(outside)
    except OSError:
        pytest.skip("this account may not make links")
    assert studio.get(ROUTE).status_code == 400
    refused = studio.send("POST", ROUTE, {"revision": "x", "accepted": [], "replace": True})
    assert refused.status_code == 400
    assert outside.read_text(encoding="utf-8") == '"""Written by Texo Flow 0"""\n'
