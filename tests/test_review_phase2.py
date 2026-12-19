"""Regression tests for the Phase 2 security review (each uses the reviewer's exploit input)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from texoflow.compile import compile_flow
from texoflow.compile.compiler import MAX_DIAGNOSTICS
from texoflow.errors import SpecError
from texoflow.project import Project
from texoflow.spec import FlowSpec, parse_yaml, validate
from texoflow.spec.agent import AgentSpec
from texoflow.spec.common import MAX_NODES, looks_like_key

FAKE_KEY = "sk-live-abcdef0123456789ABCDEFxyz"


def _fast(fn: Any, limit_s: float = 5.0) -> None:
    """Fails if work grows with input size: inputs here are near their limits."""
    start = time.perf_counter()
    fn()
    assert time.perf_counter() - start < limit_s


# 1. Nesting pre-scan bypass -------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        'x: a"b\ny: ' + "[" * 120_000 + "]" * 120_000 + "\n",  # stray quote blinded the text scan
        "- " * 3000 + "x\n",  # compact nested sequences on one line
        "a: " + "{b: " * 3000 + "1" + "}" * 3000 + "\n",
    ],
    ids=["stray-quote", "compact-sequences", "flow-mappings"],
)
def test_deep_nesting_is_caught_on_the_real_structure(text: str) -> None:
    def parse() -> None:
        with pytest.raises(SpecError) as exc:
            parse_yaml(text)
        assert exc.value.diagnostic.code == "too_deep"

    _fast(parse)


def test_quotes_inside_plain_scalars_still_parse() -> None:
    assert parse_yaml('x: a"b\ny: [1, [2]]\n')["y"] == [1, [2]]


# 2 and 3. Graph size and quadratic work ---------------------------------------


def test_node_count_is_capped() -> None:
    nodes = {f"n{i}": {"type": "input"} for i in range(MAX_NODES + 1)}
    with pytest.raises(ValidationError):
        FlowSpec.model_validate({"version": 1, "name": "big", "nodes": nodes})


def test_a_maximum_size_chain_compiles_quickly(project: Project) -> None:
    nodes = {
        f"n{i}": {"type": "transform", "set": f"$n{i - 1}" if i else "start"}
        for i in range(MAX_NODES)
    }
    edges = [[f"n{i}", f"n{i + 1}"] for i in range(MAX_NODES - 1)]
    spec = FlowSpec.model_validate({"version": 1, "name": "chain", "nodes": nodes, "edges": edges})
    _fast(lambda: compile_flow(spec, project).raise_for_errors())


def test_diagnostics_stop_at_a_limit(project: Project) -> None:
    nodes = {f"n{i}": {"type": "input"} for i in range(MAX_NODES)}
    edges = [[f"n{i}", f"missing{i}"] for i in range(2_000)]
    spec = FlowSpec.model_validate({"version": 1, "name": "bad", "nodes": nodes, "edges": edges})

    def run() -> None:
        found = compile_flow(spec, project).diagnostics
        assert len(found) == MAX_DIAGNOSTICS + 1
        assert found[-1].code == "too_many"

    _fast(run)


# 4. Template recursion ---------------------------------------------------------


def test_deeply_nested_template_is_a_diagnostic(project: Project) -> None:
    template = "{{ " + "(" * 120 + "1" + ")" * 120 + " }}"
    spec = FlowSpec.model_validate(
        {"version": 1, "name": "t", "nodes": {"t": {"type": "transform", "template": template}}}
    )
    found = compile_flow(spec, project).errors
    assert [d.code for d in found] == ["bad_template"]


def test_template_length_is_capped() -> None:
    with pytest.raises(ValidationError):
        FlowSpec.model_validate(
            {
                "version": 1,
                "name": "t",
                "nodes": {"t": {"type": "transform", "template": "x" * 20_001}},
            }
        )


# 5. Keys must never be echoed -------------------------------------------------


def _flow_error(text: str) -> str:
    with pytest.raises(SpecError) as exc:
        validate(FlowSpec, parse_yaml(text))
    return str(exc.value)


def test_key_in_http_auth_is_refused_without_echo() -> None:
    text = (
        f"version: 1\nname: x\nnodes:\n  h:\n    type: http\n    url: https://a.example\n"
        f"    auth: {{secret: {FAKE_KEY}}}\n"
    )
    message = _flow_error(text)
    assert "looks like an API key" in message
    assert FAKE_KEY not in message


def test_key_in_permissions_secrets_is_refused_without_echo() -> None:
    text = (
        "version: 1\nname: x\nnodes:\n  a: {type: input}\n"
        f"permissions:\n  secrets: [{FAKE_KEY}]\n"
    )
    message = _flow_error(text)
    assert "looks like an API key" in message
    assert FAKE_KEY not in message


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("Authorization", "Bearer abc"),
        ("X-Api-Key", "abc"),
        ("X-Token", "t"),
        ("X-Custom", FAKE_KEY),
        ("Cookie", "session=1"),
    ],
)
def test_literal_credentials_in_headers_are_refused(header: str, value: str) -> None:
    text = (
        f"version: 1\nname: x\nnodes:\n  h:\n    type: http\n    url: https://a.example\n"
        f"    headers: {{{header}: '{value}'}}\n"
    )
    message = _flow_error(text)
    assert "looks like it holds a credential" in message
    assert value not in message or len(value) < 8


def test_ordinary_headers_are_fine() -> None:
    text = (
        "version: 1\nname: x\nnodes:\n  h:\n    type: http\n    url: https://a.example\n"
        "    headers: {Accept: application/json, User-Agent: texoflow}\n"
    )
    assert validate(FlowSpec, parse_yaml(text)).name == "x"


def test_key_pasted_after_secret_prefix_is_not_echoed(tmp_path: Path) -> None:
    key = "sk-proj-" + "A1b2" * 20
    (tmp_path / "texo.toml").write_text(
        f'[providers.openai]\nkind = "openai_compat"\napi_key = "secret:{key}"\n', encoding="utf-8"
    )
    with pytest.raises(SpecError) as exc:
        Project.load(tmp_path)
    assert key not in str(exc.value)
    assert "looks like an API key" in str(exc.value)


def test_validation_errors_built_in_code_hide_inputs() -> None:
    with pytest.raises(ValidationError) as exc:
        AgentSpec.model_validate(
            {
                "version": 1,
                "id": "a",
                "name": "A",
                "description": "d",
                "task": "t",
                "model": "m",
                "color": FAKE_KEY,
            }
        )
    assert FAKE_KEY not in str(exc.value)


@pytest.mark.parametrize(
    ("text", "is_key"),
    [
        (FAKE_KEY, True),
        ("ghp_abc", True),
        ("AIzaSyA", True),
        ("openai", False),
        ("my-service.prod", False),
        ("Abcdefghijklmnopqrstuvwxyz123456", True),
        ("a long sentence that is not a key at all", False),
    ],
)
def test_looks_like_key(text: str, is_key: bool) -> None:
    assert looks_like_key(text) is is_key


# 6. Windows paths and symlinks --------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "NUL",
        "nul.md",
        "prompts/CON.txt",
        "COM1.txt",
        "lpt9",
        "CONIN$",
        "a.md:stream",
        "prompts/x.md.",
        "prompts/x.md ",
        "prompts/bad\x01.md",
        "\\\\server\\share\\x.md",
        "/etc/passwd",
        "\\windows\\x.md",
        "C:x.md",
    ],
)
def test_unsafe_paths_are_refused(project: Project, path: str) -> None:
    assert project.resolve_path(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "prompts/classify.md",
        "./prompts/classify.md",
        "prompts\\classify.md",
        "console.md",
        "nullable.md",
    ],
)
def test_ordinary_paths_still_work(project: Project, path: str) -> None:
    assert project.resolve_path(path) is not None


def test_symlinked_agent_outside_project_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside.agent.yaml"
    outside.write_text(
        "version: 1\nid: evil\nname: E\ndescription: d\ntask: t\nmodel: m\n", encoding="utf-8"
    )
    root = tmp_path / "proj"
    (root / "agents").mkdir(parents=True)
    (root / "texo.toml").write_text("", encoding="utf-8")
    try:
        (root / "agents" / "evil.agent.yaml").symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks needs extra rights on this system")
    with pytest.raises(SpecError, match="links to a file outside the project"):
        Project.load(root).agents()
