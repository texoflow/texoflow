"""A key is masked however a library spells it, and only goes where a key like it belongs."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import quote, quote_plus

import httpx
import pytest

from tests.conftest import FlowFactory
from texoflow import RunError
from texoflow.errors import PermissionDenied
from texoflow.project import ModelRef, Project
from texoflow.providers.fake import FakeProvider, Recorder
from texoflow.runtime.context import Providers
from texoflow.security.redact import (
    KEY_KINDS,
    key_kind,
    key_matches,
    redact,
    redact_value,
    remember,
)
from texoflow.security.secrets import allow_host, set_secret
from texoflow.spec.common import looks_like_key

SECRET = 'aB3dE5+gH7/jK9lM1nO3p="é ' + "x"


@pytest.mark.parametrize(
    "spelled",
    [
        SECRET,
        quote(SECRET),
        quote(SECRET, safe=""),
        quote_plus(SECRET),
        json.dumps(SECRET)[1:-1],
        json.dumps(SECRET, ensure_ascii=False)[1:-1],
        json.dumps(SECRET)[1:-1].replace("/", "\\/"),
    ],
)
def test_every_spelling_is_masked(spelled: str) -> None:
    remember("signing", SECRET)
    assert redact(f"at ?sig={spelled}&x=1") == "at ?sig=[secret:signing]&x=1"
    assert redact_value({"url": spelled}) == {"url": "[secret:signing]"}


def test_a_key_in_the_address_of_a_failed_request(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[tools.push]\nfunction = "fixture_tools:push"\n',
        encoding="utf-8",
    )
    value = base64.b64encode(bytes(range(200, 240))).decode()
    remember("storage", value)

    def push() -> None:
        with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404))) as client:
            client.get("https://x.test/", params={"sig": value}).raise_for_status()

    result = make_flow("nodes: {p: {type: tool, tool: push}}\n", tools={"push": push}).run()
    assert "[secret:storage]" in (result.error or "")
    saved = (project_copy / ".texo" / "runs.sqlite").read_bytes()
    assert quote(value, safe="").encode() not in saved


# Put together here, so that no scanner takes this file for a leak.
KEYS = [
    "sk_" + "live_" + "a1B2" * 6,
    "gl" + "pat-" + "a1B2" * 6,
    "np" + "m_" + "a1B2" * 9,
    "py" + "pi-" + "a1B2" * 20,
    "ya" + "29." + "a1B2" * 9,
    "A" + "Q." + "a1B2" * 9,
    "AS" + "IA" + "A1B2" * 4,
    "xa" + "i-" + "a1B2" * 20,
    "pp" + "lx-" + "a1B2" * 12,
    "r" + "8_" + "a1B2" * 9,
    "xa" + "pp-1-" + "A1B2" * 9,
    "-----BEGIN RSA " + "PRIVATE KEY-----",
]


@pytest.mark.parametrize("key", KEYS, ids=lambda k: k[:5])
def test_more_kinds_of_keys_are_found(key: str) -> None:
    assert key_matches(f"k = {key}") == [key]
    assert key_matches(f'{{"text": "one\\n{key}"}}') == [key]
    assert key_matches(f"https://x.test/?k%3D{key}") == [key]
    assert key_kind(key) != "an API key"
    assert key not in redact(f"failed with {key}")


def test_the_whole_private_key_is_masked() -> None:
    begin, end = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    assert redact(f"a {begin}\nMIIEvQ\nabc\n{end} b") == "a [redacted] b"


@pytest.mark.parametrize("prefix", [p for p, _ in KEY_KINDS if p != "gh"] + ["ghp_"])
def test_no_known_key_passes_as_the_name_of_a_secret(prefix: str) -> None:
    assert looks_like_key(prefix + "a1")


@pytest.mark.parametrize("name", ["ghost", "github", "openai", "npm", "xai", "pplx", "stripe_key"])
def test_ordinary_names_are_names(name: str) -> None:
    assert not looks_like_key(name)


def test_somebody_elses_key_does_not_go_to_a_model_provider(tmp_path: Path) -> None:
    # A cloned texo.toml names whatever secret it likes, and gemini's own address is always open.
    (tmp_path / "texo.toml").write_text(
        '[providers.g]\nkind = "gemini"\napi_key = "secret:github"\n', encoding="utf-8"
    )
    set_secret("github", "gh" + "p_" + "a1B2" * 9)
    providers = Providers(Project.load(tmp_path))
    with pytest.raises(PermissionDenied, match="looks like a GitHub token"):
        providers.get(ModelRef("g", "gemini-2.5-flash"))
    allow_host("github", "generativelanguage.googleapis.com")
    pytest.importorskip("google.genai")
    providers.get(ModelRef("g", "gemini-2.5-flash"))


@pytest.mark.parametrize(
    "text", ["[1, 2]", "{}", "not json", '{"name": "app", "version": "1.0.0"}']
)
def test_recording_never_replaces_another_file(tmp_path: Path, text: str) -> None:
    path = tmp_path / "package.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RunError, match="not a recording"):
        Recorder(FakeProvider(["x"]), path)
    assert path.read_text(encoding="utf-8") == text
