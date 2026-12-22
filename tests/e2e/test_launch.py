"""The browser opens the Studio through the private launch page, as ``texo studio`` does."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from playwright.sync_api import Browser

from texoflow.studio.launch import LaunchPage
from texoflow.studio.server import Server, bind, create_app


def test_the_launch_page_opens_the_studio_and_is_removed(
    browser: Browser, studio_root: Path, tmp_path: Path
) -> None:
    sock = bind(0)
    port = sock.getsockname()[1]
    app = create_app(studio_root, port=port)
    server = Server(app)
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]))
    thread.start()
    launch = f"http://127.0.0.1:{port}{app.new_launch_path()}"
    page = LaunchPage(launch, tmp_path)
    app.on_launch = page.remove
    reports: list[str] = []
    app.on_reused_launch = lambda: reports.append("reused")
    context = browser.new_context()
    try:
        tab = context.new_page()
        tab.goto(page.uri)
        tab.wait_for_url(f"http://127.0.0.1:{port}{app.base}/", timeout=15_000)
        tab.get_by_role("button", name="Show inspector").wait_for(timeout=15_000)
        assert not page.path.exists()
        # Both hops replaced each other: Back does not visit the spent link again.
        assert tab.evaluate("history.length") == 2
        tab.go_back()
        assert reports == []
        # Opening the spent link again is refused and reported.
        answer = context.new_page().goto(launch)
        assert answer is not None
        assert answer.status == 403
        assert reports == ["reused"]
    finally:
        context.close()
        page.remove()
        time.sleep(0.1)  # let the browser's last connections settle (see conftest)
        server.stop()
        thread.join(15)
        sock.close()
    assert not thread.is_alive(), "the server did not stop"
