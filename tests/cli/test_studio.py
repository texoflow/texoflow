"""``texo studio``: finds the project, prints a link, opens the browser."""

from __future__ import annotations

import builtins
import re
import signal
import threading
import time
from typing import Any

import httpx
import pytest

from tests.cli.conftest import Texo


def test_studio_needs_a_project(texo: Texo) -> None:
    result = texo("studio", "--no-open")
    assert result.exit_code == 1
    assert "texo init" in result.stderr


def test_studio_without_its_extra_says_what_to_install(
    texo: Texo, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = builtins.__import__

    def missing(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "texoflow.studio.server":
            raise ModuleNotFoundError("No module named 'uvicorn'", name="uvicorn")
        return real(name, *args, **kwargs)

    texo("init", "--bare")
    monkeypatch.setattr(builtins, "__import__", missing)
    result = texo("studio", "--no-open")
    assert result.exit_code == 1
    assert "pip install 'texoflow[studio]'" in result.stderr


def test_studio_serves_until_ctrl_c(texo: Texo, monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser gets a one-time link; Ctrl+C ends the server and says so."""
    opened: list[str] = []
    answers: list[httpx.Response] = []

    def visit(link: str) -> None:
        try:
            for _ in range(100):
                try:
                    answers.append(httpx.get(link, timeout=5))
                    break
                except httpx.ConnectError:
                    time.sleep(0.05)
        finally:
            signal.raise_signal(signal.SIGINT)

    def browser(link: str) -> bool:
        opened.append(link)
        threading.Thread(target=visit, args=(link,)).start()
        return True

    monkeypatch.setattr("webbrowser.open", browser)
    texo("init", "--bare")
    result = texo("studio")
    assert result.exit_code == 0, result.output
    link = re.search(r"http://127\.0\.0\.1:\d+/s/[\w-]+/", result.stdout)
    assert link is not None
    assert "/open/" in opened[0]
    assert "/open/" not in result.stdout  # the one-time link is only for the browser
    assert answers[0].status_code == 303
    assert link[0].endswith(answers[0].headers["location"])
    assert "The Studio is closed." in result.stdout
