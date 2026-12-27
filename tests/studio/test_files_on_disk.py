"""Files the Studio finds odd: locked, linked, with numbers or text a browser cannot hold."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.studio.conftest import ORIGIN, TOKEN, Studio
from texoflow.spec import yamlio
from texoflow.studio.watch import watch

BIG = 1234567890123456789
ROUNDED = 1234567890123456800  # what JSON.parse and JSON.stringify make of it


def link_folder(link: Path, target: Path) -> None:
    """A folder link; on Windows a junction, which needs no extra rights."""
    try:
        if sys.platform == "win32":
            command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
            subprocess.run(command, check=True, capture_output=True)  # noqa: S603 - fixed command
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("this system does not allow creating links")


def with_number(studio: Studio) -> dict[str, Any]:
    path = studio.root / "workflows" / "big.flow.yaml"
    path.write_text(
        "version: 1\nname: big\nnodes:\n"
        f"  a: {{type: transform, set: {{channel: {BIG}}}}}\n"
        "  b: {type: transform, set: {x: 1}}\n",
        encoding="utf-8",
    )
    flow: dict[str, Any] = studio.get("/api/flows/big").json()
    flow["spec"] = json.loads(json.dumps(flow["spec"]).replace(str(BIG), str(ROUNDED)))
    return flow


def test_a_large_number_survives_a_save_from_the_browser(studio: Studio) -> None:
    flow = with_number(studio)
    flow["spec"]["description"] = "changed"
    body = {"spec": flow["spec"], "revision": flow["revision"]}
    answer = studio.send("PUT", "/api/flows/big", body)
    assert answer.status_code == 200, answer.text
    text = (studio.root / "workflows" / "big.flow.yaml").read_text(encoding="utf-8")
    assert str(BIG) in text
    assert "changed" in text


def test_a_large_number_that_moved_stops_the_save(studio: Studio) -> None:
    flow = with_number(studio)
    flow["spec"]["nodes"]["b"]["set"] = flow["spec"]["nodes"].pop("a")["set"]
    body = {"spec": flow["spec"], "revision": flow["revision"]}
    answer = studio.send("PUT", "/api/flows/big", body)
    assert answer.status_code == 400
    assert str(BIG) in answer.json()["error"]["message"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/runs", {"flow": "\ud800", "inputs": {}}),
        ("/api/check/flow", {"spec": {"name": "\ud800"}}),
    ],
)
def test_half_a_character_is_answered(studio: Studio, path: str, body: Any) -> None:
    headers = {"origin": ORIGIN, "content-type": "application/json"}
    answer = studio.client.post(f"/s/{TOKEN}{path}", content=json.dumps(body), headers=headers)
    assert answer.status_code < 500
    answer.json()


def test_one_unreadable_file_does_not_hide_the_others(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.read_text, Path.read_bytes

    def refuse(number: int) -> Any:
        def read(self: Path, *args: Any, **options: Any) -> Any:
            if self.name in {"digest.flow.yaml", "writer.agent.yaml"}:
                raise PermissionError(13, "Permission denied")
            return real[number](self, *args, **options)

        return read

    monkeypatch.setattr(Path, "read_text", refuse(0))
    monkeypatch.setattr(Path, "read_bytes", refuse(1))
    flows = {f["name"]: f["problem"] for f in studio.get("/api/flows").json()}
    assert "could not be read" in flows["digest"]
    assert flows["support_triage"] is None
    agents = {a["id"]: a for a in studio.get("/api/agents").json()}
    assert agents["writer"]["spec"] is None
    assert agents["critic"]["spec"]
    assert studio.get("/api/flows/digest").json()["diagnostics"]


def test_a_layout_keeps_what_the_page_does_not_send(studio: Studio) -> None:
    path = studio.root / "workflows" / "digest.layout.json"
    view = {"x": 5.0, "y": 6.0, "zoom": 2.0}
    path.write_text(json.dumps({"version": 1, "viewport": view}), encoding="utf-8")
    body = {"layout": {"positions": {"a": {"x": 1, "y": 2}}}}
    assert studio.send("PUT", "/api/flows/digest/layout", body).status_code == 200
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["viewport"] == view
    assert saved["positions"] == {"a": {"x": 1.0, "y": 2.0}}


async def test_a_linked_folder_outside_the_project_is_not_watched(tmp_path: Path) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    (root / "workflows").mkdir(parents=True)
    outside.mkdir()
    link_folder(root / "prompts", outside)
    events: list[Any] = []
    stop = asyncio.Event()
    task = asyncio.create_task(watch(root, events.append, stop))
    try:
        await asyncio.sleep(0.5)
        (outside / "note.md").write_text("x", encoding="utf-8")
        for _ in range(50):  # wait until a change that does count has been seen
            (root / "workflows" / "a.flow.yaml").write_text(str(_), encoding="utf-8")
            await asyncio.sleep(0.2)
            if events:
                break
    finally:
        stop.set()
        await task
    assert events
    assert not any(event["prompts"] for event in events)


def test_a_file_is_parsed_once_and_again_when_its_text_changes(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed: list[str] = []
    parse = yamlio.parse_yaml

    def counted(text: str, file: Path | None = None) -> Any:
        parsed.append(file.name if file else "")
        return parse(text, file)

    monkeypatch.setattr(yamlio, "parse_yaml", counted)
    path = studio.root / "workflows" / "small.flow.yaml"
    good = "version: 1\nname: small  # its name\nnodes:\n  a: {type: transform, set: {x: 1}}\n"
    path.write_text(good, encoding="utf-8")
    first = studio.get("/api/flows/small").json()
    for _ in range(3):
        assert studio.get("/api/flows/small").json() == first
        assert studio.get("/api/project").status_code == 200
    assert parsed.count("small.flow.yaml") == 1

    path.write_text(good.replace("nodes:", "nodes: ["), encoding="utf-8")
    broken = [studio.get("/api/flows/small").json() for _ in range(3)]
    assert broken[0]["spec"] is None
    assert broken[0]["diagnostics"]
    assert broken[0] == broken[1] == broken[2]
    assert parsed.count("small.flow.yaml") == 2

    path.write_text(good.replace("x: 1", "x: 2"), encoding="utf-8")
    assert studio.get("/api/flows/small").json()["spec"]["nodes"]["a"]["set"] == {"x": 2}


def test_saving_does_not_change_what_was_kept(studio: Studio) -> None:
    path = studio.root / "workflows" / "small.flow.yaml"
    text = "version: 1\nname: small\nnodes:\n  # one\n  a: {type: transform, set: {x: 1}}\n"
    path.write_text(text, encoding="utf-8")
    flow = studio.get("/api/flows/small").json()
    flow["spec"]["nodes"]["a"]["set"] = {"x": 5}
    body = {"spec": flow["spec"], "revision": flow["revision"]}
    assert studio.send("PUT", "/api/flows/small", body).status_code == 200
    path.write_text(text, encoding="utf-8")  # the first version again, from before the save
    assert studio.get("/api/flows/small").json()["spec"]["nodes"]["a"]["set"] == {"x": 1}
