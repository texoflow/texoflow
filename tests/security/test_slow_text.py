"""Small texts made to be slow to read must not hold up the program: a timeout cannot stop them."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.conftest import FlowFactory
from texoflow.errors import CompileError, RunError, SpecError
from texoflow.project import Project
from texoflow.runtime.schema import parse_json_reply
from texoflow.security.permissions import path_matches
from texoflow.security.untrusted import defuse

SIZE = 200_000


@pytest.fixture(autouse=True)
def quick() -> Iterator[None]:
    start = time.perf_counter()
    yield
    assert time.perf_counter() - start < 5  # each took minutes before


def test_a_page_of_spaces_after_a_bracket() -> None:
    text = "<" + " " * SIZE
    assert defuse(text) == text


@pytest.mark.parametrize(
    "text", ["<untrusted>", "</untrusted>", "< / UNTRUSTED>", "<\n/\tuntrusted x>", "<  untrusted>"]
)
def test_every_spelling_of_the_tag_is_still_defused(text: str) -> None:
    assert defuse(text) == "&lt;" + text[1:]


def test_a_reply_of_empty_lines() -> None:
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_json_reply("```" + "\n" * SIZE + "x")


@pytest.mark.parametrize(
    "reply", ['```json\n{"a": 1}\n```', '```\n\n{"a": 1}\n\n```\n', '```json \r\n{"a": 1}\r\n```']
)
def test_fenced_replies_are_still_read(reply: str) -> None:
    assert parse_json_reply(reply) == {"a": 1}


def test_a_settings_key_with_very_many_dots(tmp_path) -> None:  # type: ignore[no-untyped-def]  # pytest path
    (tmp_path / "texo.toml").write_text("a." * (SIZE // 2) + "a = 1", encoding="utf-8")
    with pytest.raises(SpecError, match="dots"):
        Project.load(tmp_path)


@pytest.mark.parametrize("text", ["a = " + "[" * 5_000, "a = " + "9" * 5_000])
def test_odd_settings_are_a_plain_error(tmp_path, text: str) -> None:  # type: ignore[no-untyped-def]  # pytest path
    (tmp_path / "texo.toml").write_text(text, encoding="utf-8")
    with pytest.raises(SpecError, match="not valid TOML"):
        Project.load(tmp_path)


def _answer(make_flow: FlowFactory, body: bytes, kind: str, response: str) -> object:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, content=body, headers={"content-type": kind})
    )
    flow = make_flow(
        f"""
        nodes:
          get: {{type: http, method: GET, url: "https://api.example.com/x", response: {response}}}
        outputs: {{body: {{type: any, from: $get.body}}}}
        permissions: {{network: [api.example.com]}}
        """,
        http_transport=transport,
    )
    return flow.run().raise_for_status().outputs["body"]


@pytest.mark.parametrize("charset", ["punycode", "zlib", "idna", "unicode_escape", "nonsense"])
def test_the_server_cannot_choose_an_odd_encoding(make_flow: FlowFactory, charset: str) -> None:
    body = b"a-" * (SIZE // 2)
    found = _answer(make_flow, body, f"text/plain; charset={charset}", "text")
    assert found == body.decode()


@pytest.mark.parametrize(
    "charset", ["iso-8859-1", "windows-1252", "utf-16", "shift_jis", "gb18030"]
)
def test_ordinary_encodings_are_read(make_flow: FlowFactory, charset: str) -> None:
    text = "日本" if charset in {"shift_jis", "gb18030", "utf-16"} else "café"
    kind = f"text/plain; charset={charset}"
    assert _answer(make_flow, text.encode(charset), kind, "text") == text


def test_a_huge_number_from_a_server_is_a_plain_error(make_flow: FlowFactory) -> None:
    with pytest.raises(RunError, match="did not return valid JSON"):
        _answer(make_flow, b"9" * 5_000, "application/json", "json")


@pytest.mark.parametrize(
    ("pattern", "path"),
    [("**/" * 12 + "x", "a/" * 40 + "b"), ("*a" * 20 + "*x", "a" * 200 + "b")],
)
def test_a_file_pattern_with_many_stars(pattern: str, path: str) -> None:
    assert not path_matches(path, [pattern])
    assert path_matches(path[:-1] + "x", [pattern])


def _as_regex(pattern: str) -> str:
    spelled = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return "".join(
        spelled.get(part) or re.escape(part) for part in re.findall(r"\*\*/|\*\*|.", pattern)
    )


@given(
    st.lists(st.sampled_from(["*", "**", "**/", "?", "a", "b", "/"]), min_size=1, max_size=7),
    st.text("ab/", max_size=9),
)
def test_file_patterns_mean_what_a_regular_expression_says(parts: list[str], path: str) -> None:
    pattern = "".join(parts).strip("/")
    if "*" in pattern or "?" in pattern:
        expected = re.fullmatch(_as_regex(pattern), path) is not None
        assert path_matches(path, [pattern]) == expected


def _agents(folder: Path, delegates: dict[str, list[str]]) -> None:
    (folder / "agents").mkdir(exist_ok=True)
    for name, others in delegates.items():
        (folder / "agents" / f"{name}.agent.yaml").write_text(
            f"version: 1\nid: {name}\nname: {name}\ndescription: d\ntask: t\nmodel: fast\n"
            f"delegates: [{', '.join(others)}]\n",
            encoding="utf-8",
        )


def test_agents_that_all_ask_each_other_in_turn(make_flow: FlowFactory, project_copy: Path) -> None:
    names = [f"a{n}" for n in range(30)]
    _agents(project_copy, {name: names[n + 1 :] for n, name in enumerate(names)})
    make_flow("nodes:\n  ask: {type: agent, agent: a0, input: Hi}\n")
    _agents(project_copy, {"a29": ["a0"]})
    with pytest.raises(CompileError, match="in a circle: a0 → a29 → a0"):
        make_flow("nodes:\n  ask: {type: agent, agent: a0, input: Hi}\n")


def test_settings_with_many_long_names(tmp_path: Path) -> None:
    long = ".".join("a" * 990)
    text = f"[{long}]\n" + "".join(f"k{n}.{long} = 1\n" for n in range(120))
    (tmp_path / "texo.toml").write_text(text, encoding="utf-8")
    with pytest.raises(SpecError, match="a name has more than 100 dots"):
        Project.load(tmp_path)


def test_a_file_full_of_mistakes(make_flow: FlowFactory) -> None:
    wrong = "".join(f"  netwrk{n}: x\n" for n in range(500))
    with pytest.raises(SpecError) as caught:
        make_flow("nodes:\n  a: {type: transform, set: {a: 1}}\npermissions:\n" + wrong)
    assert len(caught.value.diagnostics) == 201
    assert "Did you mean 'network'?" in caught.value.diagnostics[0].fix
    assert caught.value.diagnostics[-1].message == "Stopped after 200 problems."
