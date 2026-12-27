"""The Studio's front door: every request passes these checks before any route sees it.

1. **Host** must be ``127.0.0.1:<port>`` or ``localhost:<port>``. A web page that points its own
   domain at 127.0.0.1 (DNS rebinding) sends its own name and is refused.
2. **Origin** and ``Sec-Fetch-Site``, when the browser sends them, must be this server. Requests
   that change something must carry an Origin. The one exception is the browser's first page
   load of the one-time launch link, which comes from a local file (see ``launch.py``).
3. **Token**: every address starts with ``/s/<token>/``, a random value made for this session.
   It is in the path, not in a cookie, because browsers send cookies for 127.0.0.1 to every
   local server whatever its port.

Every answer, refusals included, carries the security headers. There are no CORS headers.
"""

from __future__ import annotations

import html
import json
import secrets
import time
from collections.abc import Callable, Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

PREFIX = "/s/"
LAUNCH_SECONDS = 60
MAX_BODY_BYTES = 1_048_576
SAFE_METHODS = frozenset({"GET", "HEAD"})
CSP = "; ".join(
    (
        "default-src 'self'",
        "base-uri 'none'",
        "object-src 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    )
)
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    # The address holds the token: never pass it on to another site.
    (b"referrer-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cache-control", b"no-store"),
)
OPEN_LINK = "Open the link that 'texo studio' printed in your terminal."


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Guard:
    """ASGI middleware around the whole Studio app."""

    def __init__(self, app: ASGIApp, *, token: str, port: int) -> None:
        self.app = app
        self.hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        self._token = token
        self._launch = ""
        self._launch_ends = 0.0  # 0: no link, or already used
        self.on_stop: Callable[[], None] = lambda: None
        """Called when the server is asked to stop (ends the open event streams)."""
        self.on_reused_launch: Callable[[], None] = lambda: None
        """Called when the launch link is opened again: two programs had it."""
        self.on_launch: Callable[[], None] = lambda: None
        """Called when the launch link is first opened, whether in time or not."""

    def new_launch_path(self) -> str:
        """A path that works once and leads to the session address.

        The browser reaches it through a private local file, so it is in no command line. It
        also ends after a minute, and if somebody is quicker than the browser, the browser's
        own visit is the second one and ``on_reused_launch`` says so.
        """
        self._launch = secrets.token_urlsafe(32)
        self._launch_ends = time.monotonic() + LAUNCH_SECONDS
        return f"/open/{self._launch}"

    @property
    def base(self) -> str:
        return f"{PREFIX}{self._token}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # the Studio has no websockets
            await send({"type": "websocket.close", "code": 1008})
            return

        async def guarded_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                ours = {name for name, _ in SECURITY_HEADERS}
                kept = [(k, v) for k, v in message.get("headers", []) if k.lower() not in ours]
                message = {**message, "headers": [*kept, *SECURITY_HEADERS]}
            await send(message)

        refused = self._refusal(scope)
        if refused is not None:
            await _refuse(guarded_send, 403, *refused)
            return
        path: str = scope["path"]
        if self._spend_launch(path):
            await _hop(guarded_send, f"{self.base}/")
            return
        rest = self._after_token(path)
        if rest is None:
            await _refuse(guarded_send, 403, "This address has no valid session token.", OPEN_LINK)
            return
        if rest == "":
            await _redirect(guarded_send, f"{self.base}/")
            return
        # Routes and logs below never see the token.
        inner = {**scope, "path": rest, "raw_path": rest.encode("utf-8"), "root_path": ""}
        await self.app(inner, receive, guarded_send)

    # -------------------------------------------------------------- checks

    def _refusal(self, scope: Scope) -> tuple[str, str] | None:
        """Why a request is refused, by where it comes from; None if it may go on."""
        host = _single(scope["headers"], b"host")
        if host is None or host.lower() not in self.hosts:
            return ("The Studio only answers on this computer's own address.", OPEN_LINK)
        origin_values = _all(scope["headers"], b"origin")
        if any(origin != f"http://{host.lower()}" for origin in origin_values):
            return ("Another website tried to reach the Studio, so it refused.", OPEN_LINK)
        if scope["method"] not in SAFE_METHODS and len(origin_values) != 1:
            return ("Changes must come from the Studio page itself.", OPEN_LINK)
        # "none" is a person typing or clicking the link outside the browser.
        sites = _all(scope["headers"], b"sec-fetch-site")
        allowed = {"same-origin", "none"}
        if self._is_launch_visit(scope):
            allowed.add("cross-site")  # a local file's page counts as another site
        if any(site not in allowed for site in sites):
            return ("Another website tried to reach the Studio, so it refused.", OPEN_LINK)
        return None

    def _after_token(self, path: str) -> str | None:
        """The path after ``/s/<token>``, or None when the token is missing or wrong."""
        if not path.startswith(PREFIX):
            return None
        given, slash, rest = path[len(PREFIX) :].partition("/")
        if not secrets.compare_digest(given.encode("utf-8"), self._token.encode("utf-8")):
            return None
        return slash + rest

    def _spend_launch(self, path: str) -> bool:
        """Whether this is the one-time link. It opens the Studio once, within its time."""
        if not self._launch or not path.startswith("/open/"):
            return False
        given = path.removeprefix("/open/")
        if not secrets.compare_digest(given.encode("utf-8"), self._launch.encode("utf-8")):
            return False
        ends, self._launch_ends = self._launch_ends, 0.0
        in_time = time.monotonic() < ends
        if ends == 0.0:
            self.on_reused_launch()
        else:
            self.on_launch()
        return in_time

    def _is_launch_visit(self, scope: Scope) -> bool:
        """A browser loading the launch link as a page: not a script, form or frame."""
        headers = scope["headers"]
        return (
            bool(self._launch)  # a link was made; once spent, a visit is still reported
            and scope["method"] == "GET"
            and scope["path"].startswith("/open/")
            and _single(headers, b"sec-fetch-mode") == "navigate"
            and _single(headers, b"sec-fetch-dest") == "document"
        )


def _all(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> list[str]:
    return [value.decode("latin-1") for key, value in headers if key.lower() == name]


def _single(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> str | None:
    values = _all(headers, name)
    return values[0] if len(values) == 1 else None


async def _refuse(send: Send, status: int, message: str, fix: str) -> None:
    body = json.dumps({"error": {"message": message, "fix": fix, "code": "refused"}}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _hop(send: Send, location: str) -> None:
    """A page that moves on to ``location`` itself.

    A redirect would keep the launch visit's "cross-site" for the next request too; a page of
    our own makes it "same-origin", so the session address needs no exception.
    """
    target = html.escape(location, quote=True)
    body = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={target}">'
        f'<title>Opening Texo Studio</title><a href="{target}">Open the Studio</a></html>'
    ).encode()
    headers = [
        (b"content-type", b"text/html; charset=utf-8"),
        (b"content-length", str(len(body)).encode()),
    ]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _redirect(send: Send, location: str) -> None:
    headers = [(b"location", location.encode("ascii")), (b"content-length", b"0")]
    await send({"type": "http.response.start", "status": 303, "headers": headers})
    await send({"type": "http.response.body", "body": b""})
