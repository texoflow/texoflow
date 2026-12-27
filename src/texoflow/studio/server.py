"""Builds the Studio app and serves it on 127.0.0.1."""

from __future__ import annotations

import asyncio
import contextlib
import mimetypes
import os
import socket
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from importlib import resources
from pathlib import Path
from types import FrameType
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from uvicorn.protocols.http.h11_impl import H11Protocol

from texoflow.errors import TexoError
from texoflow.project import Project
from texoflow.studio.api import Api
from texoflow.studio.events import Hub
from texoflow.studio.guard import Guard, new_token
from texoflow.studio.launch import LaunchPage, private_parent
from texoflow.studio.runs import Runs
from texoflow.studio.trial import Trials
from texoflow.studio.watch import watch
from texoflow.studio.workspace import Workspace

HOST = "127.0.0.1"
DEFAULT_PORT = 4747
"""The same port each time keeps the theme choice, which browsers store per address."""
PAGES = ("/", "/styleguide")
NOT_BUILT = (
    "The Studio's interface has not been built in this checkout.\n"
    "Build it with: cd frontend && npm ci && npm run build\n"
)

# Windows can take these from the registry, where other programs change them; with nosniff a
# wrong type would stop the page from loading.
for _kind, _suffix in (
    ("text/javascript", ".js"),
    ("text/css", ".css"),
    ("font/woff2", ".woff2"),
    ("image/svg+xml", ".svg"),
):
    mimetypes.add_type(_kind, _suffix)


def static_folder() -> Path:
    return Path(str(resources.files("texoflow.studio"))) / "static"


def create_app(
    root: Path,
    *,
    port: int,
    token: str | None = None,
    static: Path | None = None,
    load_options: Mapping[str, Any] | None = None,
) -> Guard:
    """The whole Studio behind its guard. ``load_options`` are extra arguments for ``load()``."""
    hub = Hub()
    workspace = Workspace(root)
    runs = Runs(workspace, hub.publish, load_options)
    folder = static if static is not None else static_folder()

    async def page(request: Request) -> Response:
        index = folder / "index.html"
        if not index.is_file():
            return PlainTextResponse(NOT_BUILT, status_code=503)
        return FileResponse(index, media_type="text/html")

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        stop = asyncio.Event()
        watching = asyncio.create_task(watch(workspace.root, hub.publish, stop))
        try:
            yield
        finally:
            hub.close()
            stop.set()
            await runs.close()
            await watching

    app = Starlette(
        routes=[
            *Api(workspace, runs, hub, Trials(workspace, load_options)).routes(),
            *(Route(path, page, methods=["GET"]) for path in PAGES),
            *([Mount("/", StaticFiles(directory=folder))] if folder.is_dir() else []),
        ],
        lifespan=lifespan,
    )
    guard = Guard(app, token=token or new_token(), port=port)
    guard.on_stop = hub.close
    return guard


def bind(port: int | None = None) -> socket.socket:
    """A listening socket on 127.0.0.1. Without a ``port``: the usual one, or any free one."""
    try:
        return _listen(DEFAULT_PORT if port is None else port)
    except OSError:
        if port is None:
            return _listen(0)
        raise TexoError(
            f"Port {port} is already in use.",
            "Close the other program, pick another --port, or leave --port out.",
            code="port_in_use",
        ) from None


def _listen(port: int) -> socket.socket:
    """A socket for this computer only, on a port that nobody else can take over."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # Without this, another program could take over the same port on Windows.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif os.name == "posix":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


class _Connection(H11Protocol):
    """Works around asyncio on Windows leaving a connection open that the browser cut off.

    After ``connection_lost`` asyncio shuts the socket down, which raises when the other side is
    already gone, and then never closes it. Stopping the Studio would wait for that connection.
    Closing the socket here first makes asyncio skip the step that fails.
    """

    def connection_lost(self, exc: Exception | None) -> None:
        super().connection_lost(exc)
        sock = getattr(self.transport, "_sock", None)
        if sys.platform == "win32" and sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                sock.close()


class Server(uvicorn.Server):
    """Uvicorn that ends open event streams first; it would otherwise wait for them to close."""

    def __init__(self, app: Guard) -> None:
        super().__init__(
            uvicorn.Config(
                app,
                host=HOST,
                http=_Connection,
                log_level="warning",
                access_log=False,  # addresses hold the token
                server_header=False,
                proxy_headers=False,
                ws="none",
                lifespan="on",
                timeout_graceful_shutdown=3,
            )
        )
        self._guard = app
        self._loop: asyncio.AbstractEventLoop | None = None

    async def serve(self, sockets: list[socket.socket] | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        await super().serve(sockets)

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self.stop()
        super().handle_exit(sig, frame)

    def stop(self) -> None:
        """Ask the server to finish. Safe to call from a signal handler or another thread."""
        self.should_exit = True
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._guard.on_stop)


def serve(
    project: Project,
    *,
    port: int | None = None,
    announce: Callable[[str], None],
    open_browser: Callable[[str], Any] | None = None,
    warn: Callable[[], None] = lambda: None,
) -> None:
    """Serve the Studio for ``project`` until Ctrl+C.

    ``warn`` is called if the browser's one-time link is used twice.
    """
    sock = bind(port)
    page: LaunchPage | None = None
    try:
        origin = f"http://{HOST}:{sock.getsockname()[1]}"
        app = create_app(project.root, port=sock.getsockname()[1])
        app.on_reused_launch = warn
        announce(f"{origin}{app.base}/")
        if open_browser is not None:
            link = f"{origin}{app.new_launch_path()}"
            parent = private_parent(sys.platform, os.environ)
            if parent is not None:
                page = LaunchPage(link, parent)
                app.on_launch = page.remove
                link = page.uri
            open_browser(link)
        with contextlib.suppress(KeyboardInterrupt):  # uvicorn re-raises Ctrl+C when done
            Server(app).run(sockets=[sock])
    finally:
        if page is not None:
            page.remove()
        sock.close()
