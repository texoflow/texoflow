"""``import texoflow`` loads no provider SDK, web server or terminal library until one is used."""

from __future__ import annotations

import json
import subprocess
import sys

HEAVY = [
    *("openai", "anthropic", "google.genai", "httpx", "httpx2"),
    *("starlette", "uvicorn", "watchfiles", "playwright"),
    *("typer", "click", "rich", "jinja2", "keyring"),
]


def loaded(code: str) -> set[str]:
    done = subprocess.run(  # noqa: S603 - our own interpreter with fixed code
        [sys.executable, "-c", f"{code}\nimport json, sys; print(json.dumps(list(sys.modules)))"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return set(json.loads(done.stdout))


def test_import_texoflow_is_light() -> None:
    modules = loaded("import texoflow")
    assert "texoflow" in modules
    assert modules.isdisjoint(HEAVY)


def test_the_command_line_loads_no_sdk_or_server() -> None:
    modules = loaded("import texoflow.cli")
    assert modules.isdisjoint(["openai", "anthropic", "google.genai", "starlette", "uvicorn"])
