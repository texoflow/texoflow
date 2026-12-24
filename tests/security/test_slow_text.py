"""Small texts made to be slow to read must not hold up the program: a timeout cannot stop them."""

from __future__ import annotations

import time
from collections.abc import Iterator

import httpx
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import RunError, SpecError
from texoflow.project import Project
from texoflow.runtime.schema import parse_json_reply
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
