"""``texo studio``: finds the project, prints a link, opens the browser."""

from __future__ import annotations

import builtins
import re
import signal
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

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
    assert 'pip install "texoflow[studio]"' in result.stderr


def test_studio_serves_until_ctrl_c(
    texo: Texo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The browser gets a private local page, not a link; Ctrl+C ends the server and says so."""
    opened: list[str] = []
    pages: list[str] = []
    answers: list[httpx.Response] = []

    def visit(uri: str) -> None:
        try:
            page = Path(url2pathname(urlparse(uri).path))
            pages.append(page.read_text("utf-8"))
            launch = re.search(r'url=(http://127\.0\.0\.1:\d+/open/[\w-]+)"', pages[0])
            assert launch is not None
            answers.append(get_when_up(launch[1]))
            pages.append("gone" if not page.exists() else "still there")
        finally:
            signal.raise_signal(signal.SIGINT)

    def browser(uri: str) -> bool:
        opened.append(uri)
        threading.Thread(target=visit, args=(uri,)).start()
        return True

    monkeypatch.setattr("webbrowser.open", browser)
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr("texoflow.studio.server.private_parent", lambda platform, env: private)
    texo("init", "--bare")
    result = texo("studio")
    assert result.exit_code == 0, result.output
    link = re.search(r"http://127\.0\.0\.1:\d+/s/[\w-]+/", result.stdout)
    assert link is not None
    assert opened[0].startswith("file:")
    assert "/open/" not in opened[0]  # nothing secret in the browser's command line
    assert "/open/" not in result.stdout  # the one-time link is only for the browser
    assert answers[0].status_code == 200
    assert link[0].removeprefix(link[0].split("/s/")[0]) in answers[0].text
    assert pages[1] == "gone"  # removed as soon as the link was used
    assert not Path(url2pathname(urlparse(opened[0]).path)).parent.exists()
    assert "The Studio is closed." in result.stdout


def test_where_browsers_cannot_read_the_page_they_get_the_link(
    texo: Texo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux snap browsers cannot see temporary files, so they get the one-time link."""
    opened: list[str] = []
    answers: list[httpx.Response] = []

    def visit(link: str) -> None:
        try:
            answers.append(get_when_up(link))
        finally:
            signal.raise_signal(signal.SIGINT)

    def browser(link: str) -> bool:
        opened.append(link)
        threading.Thread(target=visit, args=(link,)).start()
        return True

    monkeypatch.setattr("webbrowser.open", browser)
    monkeypatch.setattr("texoflow.studio.server.private_parent", lambda platform, env: None)
    texo("init", "--bare")
    result = texo("studio")
    assert result.exit_code == 0, result.output
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/open/[\w-]+", opened[0])
    assert answers[0].status_code == 200
    assert "The Studio is closed." in result.stdout


def test_where_the_launch_page_goes(tmp_path: Path) -> None:
    import tempfile

    from texoflow.studio.launch import private_parent

    assert private_parent("linux", {}) is None  # snap browsers cannot read it
    # Windows: the user's own profile, never TEMP, which may be shared.
    assert private_parent("win32", {"LOCALAPPDATA": str(tmp_path), "TEMP": "C:/Temp"}) == tmp_path
    assert private_parent("win32", {}) is None
    assert private_parent("win32", {"LOCALAPPDATA": str(tmp_path / "missing")}) is None
    assert private_parent("darwin", {}) == Path(tempfile.gettempdir())


def get_when_up(link: str) -> httpx.Response:
    for _ in range(100):
        try:
            return httpx.get(link, timeout=5)
        except httpx.ConnectError:
            time.sleep(0.05)
    raise AssertionError(f"the Studio did not answer at {link}")
