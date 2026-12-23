"""The built Studio in a real browser, over a real server, with a scripted provider."""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, ConsoleMessage, Locator, Page, Request, sync_playwright

from tests.conftest import public_resolver
from tests.studio.conftest import serving
from texoflow.cli.scaffold import init_project
from texoflow.providers import FakeProvider
from texoflow.providers.base import ChatRequest, ChatResponse
from texoflow.studio.server import static_folder

FILES = Path(__file__).parent / "project"
SCREENS = Path(__file__).parents[2] / ".texo" / "screens"


def step(page: Page, name: str) -> Locator:
    """A step on the canvas, by the start of its name. Threads are named "Thread from ..."."""
    return page.get_by_role("group", name=re.compile("^" + re.escape(name)))


def join(page: Page, source: str, target: str) -> None:
    """Pull a thread from one step's knot to the next step's, as a person does with a mouse."""
    start = page.locator(f'.react-flow__node[data-id="{source}"]')
    start.hover()
    out = start.locator(".react-flow__handle.source").bounding_box()
    into = page.locator(f'.react-flow__node[data-id="{target}"] .react-flow__handle.target')
    end = into.bounding_box()
    assert out is not None
    assert end is not None
    page.mouse.move(out["x"] + out["width"] / 2, out["y"] + out["height"] / 2)
    page.mouse.down()
    page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=12)
    page.mouse.up()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(__file__).parent in item.path.parents:
            item.add_marker(pytest.mark.e2e)


class PacedProvider(FakeProvider):
    """Scripted answers; call ``hold_at`` waits (a run in progress) until a test clears it."""

    hold_at: int | None = None

    async def complete(self, request: ChatRequest) -> ChatResponse:
        while self.hold_at is not None and len(self.calls) >= self.hold_at:
            await asyncio.sleep(0.05)
        return await super().complete(request)


@pytest.fixture(scope="package")
def browser() -> Iterator[Browser]:
    if not (static_folder() / "index.html").is_file():
        pytest.skip("build the Studio first: cd frontend && npm ci && npm run build")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def studio_root(tmp_path: Path) -> Path:
    """A project with the support triage template and a six-step workflow."""
    root = tmp_path / "corner-shop"
    init_project(root, "support_triage")
    shutil.copytree(FILES, root, dirs_exist_ok=True)
    return root


class Open:
    """``open_studio(root, provider, path=..., scheme=...)`` -> a page showing the Studio."""

    def __init__(self, browser: Browser, cleanup: ExitStack[bool | None]) -> None:
        self.browser = browser
        self.cleanup = cleanup
        self.problems: list[str] = []
        self.requests_may_fail = False
        """Set by tests that cut the page off: the browser logs each failed request."""
        self.server = ExitStack[bool | None]()
        cleanup.push(self.server)
        # Runs after the pages close and before the server stops: a connection that arrives just as
        # the listener closes is dropped unclosed by asyncio (CPython 3.12 on Windows).
        cleanup.callback(time.sleep, 0.1)

    def stop_server(self) -> None:
        """Stop the Studio while its page is open."""
        self.requests_may_fail = True
        self.server.close()

    def __call__(
        self,
        root: Path,
        provider: FakeProvider | None = None,
        *,
        path: str = "/",
        width: int = 1440,
        scheme: Any = "light",
        scale: int = 1,
    ) -> Page:
        load_options = {"provider": provider or FakeProvider(), "resolver": public_resolver}
        base = self.server.enter_context(serving(root, load_options=load_options))
        return self.visit(base + path, width=width, scheme=scheme, scale=scale)

    def visit(
        self, address: str, *, width: int = 1440, scheme: Any = "light", scale: int = 1
    ) -> Page:
        """Open a session address, wherever the Studio behind it was started."""
        context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            color_scheme=scheme,
            device_scale_factor=scale,
        )
        self.cleanup.callback(context.close)
        page = context.new_page()
        page.set_default_timeout(10_000)
        self._watch(page, address.partition("/s/")[0])
        page.goto(address)
        page.evaluate("document.fonts.ready")
        return page

    def _watch(self, page: Page, origin: str) -> None:
        def on_console(message: ConsoleMessage) -> None:
            cut_off = self.requests_may_fail and "Failed to load resource" in message.text
            if message.type == "error" and not cut_off:
                self.problems.append(f"console: {message.text} {message.location['url']}")

        def on_request(request: Request) -> None:
            if not request.url.startswith(origin + "/"):
                self.problems.append(f"request to another site: {request.url}")

        page.on("pageerror", lambda error: self.problems.append(f"script error: {error}"))
        page.on("console", on_console)
        page.on("request", on_request)


@pytest.fixture
def open_studio(browser: Browser) -> Iterator[Open]:
    """Fails the test on any script error, console error or request to another site."""
    with ExitStack[bool | None]() as cleanup:
        opener = Open(browser, cleanup)
        yield opener
    assert opener.problems == []
