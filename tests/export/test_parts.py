"""The parts copied into exported files decide the same as the runtime they stand in for."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from texoflow.export.material import schema_for_checking
from texoflow.export.parts import common, files, web
from texoflow.export.parts.openai_sdk import is_strict
from texoflow.runtime import schema as runtime
from texoflow.security.permissions import host_allowed, path_matches
from texoflow.spec.fields import FieldSpec, object_of

NAMES = st.sampled_from(["a", "b", "c d", "the reply"])
VALUES: dict[str, Any] = {
    "string": st.text(max_size=4),
    "number": st.integers(-3, 3) | st.floats(-3, 3, allow_nan=False),
    "integer": st.integers(-3, 3),
    "boolean": st.booleans(),
}
ANYTHING = st.recursive(
    st.none() | st.booleans() | st.integers(-3, 3) | st.sampled_from([1.0, 2.5]) | st.text("ab"),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(NAMES, inner, max_size=3),
    max_leaves=6,
)


@st.composite
def fields(draw: Any, depth: int = 2) -> FieldSpec:
    kinds = [*VALUES, "any", *(["array", "object"] if depth else [])]
    kind = draw(st.sampled_from(kinds))
    settings_: dict[str, Any] = {"type": kind, "required": draw(st.booleans())}
    if kind in VALUES:
        if draw(st.booleans()):
            settings_["enum"] = draw(st.lists(VALUES[kind], min_size=1, max_size=3, unique=True))
        if draw(st.booleans()):
            settings_["default"] = draw(st.sampled_from(settings_.get("enum") or [None]))
    if kind == "array" and draw(st.booleans()):
        settings_["items"] = draw(fields(depth=depth - 1))
    if kind == "object" and draw(st.booleans()):
        settings_["properties"] = draw(st.dictionaries(NAMES, fields(depth=depth - 1), max_size=3))
    return FieldSpec.model_validate(settings_)


@st.composite
def near(draw: Any, spec: FieldSpec) -> Any:
    """A value that often fits a field, and is often wrong in one place."""
    if draw(st.integers(0, 9)) == 0:
        return draw(ANYTHING)
    if spec.enum is not None:
        return draw(st.sampled_from(spec.enum))
    if spec.kind == "array":
        return draw(st.lists(near(spec.items) if spec.items else ANYTHING, max_size=3))
    if spec.kind == "object" and spec.properties:
        return {
            name: draw(near(inner))
            for name, inner in spec.properties.items()
            if draw(st.integers(0, 5))
        }
    return draw(VALUES.get(spec.kind, ANYTHING))


@settings(max_examples=400, deadline=None)
@given(st.data())
def test_answers_are_judged_the_same(data: st.DataObject) -> None:
    spec = object_of(data.draw(st.dictionaries(NAMES, fields(), max_size=3)))
    text = json.dumps(data.draw(near(spec)))
    value = runtime.parse_json_reply(text)
    wrong = runtime.problems(value, spec)
    found, said = common.read_answer(text, schema_for_checking(spec))
    assert said == wrong
    if not wrong:
        assert found == runtime.with_defaults(value, spec)
        assert repr(found) == repr(runtime.with_defaults(value, spec))  # 3 is not 3.0


@pytest.mark.parametrize(
    "text",
    [
        "", "null", "{", "[1", '```json\n{"a": "x"}\n```', '```\n{"a": "x"}\n```\n',
        'Here: {"a": "x"}', "NaN", '{"a": NaN}', '{"a": Infinity}', '{"a": 1e999}',
        '{"a": "\\ud800"}', "[" * 100_000, '{"a": "x", "a": "y"}', '{"a": ' + "9" * 5000 + "}",
    ],
)  # fmt: skip
def test_odd_replies_are_judged_the_same(text: str) -> None:
    spec = object_of({"a": FieldSpec(type="any")})
    try:
        value: Any = runtime.parse_json_reply(text)
        wrong = runtime.problems(value, spec)
    except ValueError as error:
        value, wrong = None, [str(error)]
    found, said = common.read_answer(text, schema_for_checking(spec))
    assert bool(said) == bool(wrong), (said, wrong)
    if not wrong:
        assert found == value


SEGMENTS = st.sampled_from(["a", "b.md", "*", "**", "*.md", "?", ".x", "a b", "[a]", "a\nb"])


@settings(max_examples=500, deadline=None)
@given(st.lists(SEGMENTS, min_size=1, max_size=4), st.lists(SEGMENTS, min_size=1, max_size=4))
def test_paths_match_the_same(name: list[str], pattern: list[str]) -> None:
    path = "/".join(part.replace("*", "q").replace("?", "z") for part in name)
    for wanted in ("/".join(pattern), "/".join(pattern) + "/"):
        assert files._may_use(path, [[wanted]]) == path_matches(path, [wanted]), (path, wanted)


def test_a_huge_folder_is_not_read_to_the_end(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(files, "ROOT", tmp_path.resolve())
    monkeypatch.setattr("texoflow.tools.MAX_FOLDER_ENTRIES", 5)
    for number in range(7):
        (tmp_path / f"{number}.md").write_text("x", encoding="utf-8")
    found = files.read_folder([["**"]], ".")
    assert len(found["files"]) == 5
    assert "Name a smaller folder" in found["stopped"]


@pytest.mark.parametrize("host", ["a.com", "b.a.com", "xa.com", "c.b.a.com", "com", "a.com.evil"])
@pytest.mark.parametrize("name", ["a.com", "*.a.com", "b.a.com", "*.com"])
def test_hosts_match_the_same(host: str, name: str) -> None:
    assert web.is_allowed_host(host, [name]) == host_allowed(host, [name])


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path.resolve() / "project"
    for name in ("notes/a.md", "notes/deep/b.txt", "notes/.hidden/c.md", "notes/node_modules/d.md",
                 "notes/.env", "notes/e.csv", "other/f.md"):  # fmt: skip
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(f"text of {name}", encoding="utf-8")
    (tmp_path / "outside.md").write_text("outside", encoding="utf-8")
    monkeypatch.setattr(files, "ROOT", root)
    return root


def test_files_that_may_be_read(project: Path) -> None:
    notes = [["notes/**"]]
    assert files.read_file(notes, "notes/a.md")["text"] == "text of notes/a.md"
    found = files.read_folder(notes, "notes")
    assert [file["path"] for file in found["files"]] == ["notes/a.md", "notes/deep/b.txt"]
    # Every list has to allow a file: the workflow's and the agent's.
    with pytest.raises(common.StepFailed, match="not one of the files"):
        files.read_file([["notes/**"], ["other/**"]], "notes/a.md")
    with pytest.raises(common.StepFailed, match="does not exist"):
        files.read_file(notes, "notes/none.md")
    with pytest.raises(common.StepFailed, match="does not exist"):
        files.read_folder(notes, "nowhere")


@pytest.mark.parametrize(
    "path",
    [
        "../outside.md", "notes/../../outside.md", "/etc/passwd", "C:/Windows/win.ini",
        "\\\\server\\share\\x.md", "notes\\..\\..\\outside.md", "notes/a.md:stream", "notes/a\0.md",
        "notes/.env", "notes/../notes/.env", "other/f.md",
    ],
)  # fmt: skip
def test_files_that_may_not_be_used(path: str, project: Path) -> None:
    for use in (
        lambda: files.read_file([["notes/**"]], path),
        lambda: files.write_file([["notes/**"]], path, "x"),
    ):
        with pytest.raises((common.StepFailed, ValueError)):
            use()
    assert (project.parent / "outside.md").read_text(encoding="utf-8") == "outside"


def test_files_that_may_be_written(project: Path) -> None:
    everything = [["**"]]
    assert files.write_file(everything, "out/new.md", "hé")["written"] == 2
    assert (project / "out/new.md").read_text(encoding="utf-8") == "hé"
    for code in ("tool.py", "texo.toml", "workflows/x.flow.yaml", ".github/workflows/x.yml"):
        with pytest.raises(common.StepFailed):
            files.write_file(everything, code, "x")


def test_a_link_out_of_the_project_is_not_followed(project: Path) -> None:
    link = project / "notes" / "link.md"
    try:
        link.symlink_to(project.parent / "outside.md")
    except OSError:
        pytest.skip("this account may not make links")
    with pytest.raises(common.StepFailed, match="outside the project"):
        files.read_file([["**"]], "notes/link.md")
    paths = [file["path"] for file in files.read_folder([["**"]], "notes")["files"]]
    assert "notes/link.md" not in paths


@pytest.mark.parametrize(
    "url",
    ["https://evil.com/", "file:///etc/passwd", "a.com", "https://a.com@evil.com/", "https://",
     "https://user:pw@a.com/", "ftp://a.com/", "https://a.com.evil.com/", "http://[::1"],
)  # fmt: skip
def test_pages_that_may_not_be_read(url: str) -> None:
    with pytest.raises(common.StepFailed):
        asyncio.run(web.fetch_url([["a.com", "*.a.com"]], url))


def test_schemas_openai_can_hold_a_model_to() -> None:
    spec = object_of({"a": FieldSpec(type="string")})
    assert is_strict(runtime.json_schema(spec))
    spec = object_of({"a": FieldSpec(type="string", required=False)})
    assert not is_strict(runtime.json_schema(spec))
