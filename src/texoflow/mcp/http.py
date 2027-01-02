"""Reaches an MCP service under the same rules as an ``http`` step.

The SDK builds the requests; ``CheckedTransport`` decides about each one before it leaves. Only the
address in ``texo.toml`` is ever used, after every address behind its name was checked, and the
token is added here so that the SDK never holds it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2

from texoflow.errors import RunError
from texoflow.security.hidden import visible
from texoflow.security.net import Resolver, checked_address, on_this_computer
from texoflow.security.permissions import Grant, denied

MAX_RESPONSE_BYTES = 5_000_000
"""For one response. A stream that stays open counts as one."""
CONNECT_TIMEOUT_S = 30.0
_REFUSED = frozenset({401, 403})
_READABLE = ("application/json", "text/event-stream")
NOT_DONE, MAYBE_DONE = -32600, -39000
"""Codes of errors: the first is JSON-RPC's for a request that is refused, the second our own."""
_MAYBE_DONE_STATUS = frozenset({408, 499})
"""Somebody on the way stopped waiting. So does every 5xx: the service may have done the work."""


class CheckedTransport(httpx2.AsyncBaseTransport):
    """Sends requests to one address, or to none."""

    def __init__(
        self,
        url: str,
        *,
        what: str,
        grant: Grant,
        resolver: Resolver,
        authorize: Callable[[str, bool], dict[str, str]],
        inner: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = httpx2.URL(url)
        self.what = what
        self.grants = [grant]
        """Every caller's permissions: an address must be allowed to all of them."""
        self.refused: RunError | None = None
        """Why a request was not sent or its answer not used; the SDK only knows that it failed."""
        self._resolver = resolver
        self._authorize = authorize
        self._inner = inner or httpx2.AsyncHTTPTransport(verify=True, trust_env=False)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """One request, checked before it is sent and after it is answered."""
        if request.method == "GET":  # the SDK would keep a stream open for messages we never use
            return httpx2.Response(405, request=request)
        call = _call_in(await request.aread())
        try:
            response = await self._send(request)
        except RunError as error:
            self.refused = self.refused or error
            raise httpx2.RequestError("refused by Texo Flow", request=request) from None
        return response if call is None else await _told_apart(response, call)

    async def _send(self, request: httpx2.Request) -> httpx2.Response:
        host = self.url.host
        if request.url != self.url:
            denied(
                f"{self.what} asked for another address ({visible(str(request.url))[:200]}).",
                f"Only the url in texo.toml is used. If the service has moved, and you trust the "
                f"new address, change url there and run: texo mcp trust {_name(self.what)}",
                None,
            )
        port = self.url.port or (443 if self.url.scheme == "https" else 80)
        for grant in self.grants:
            grant.check_host(host, node=None, what=self.what)
        strictest = min(self.grants, key=lambda grant: grant.private_network)
        address = await checked_address(
            host, port, grant=strictest, resolver=self._resolver, node=None, what=self.what
        )
        local = on_this_computer(host, address)
        if self.url.scheme != "https" and not local:
            denied(
                f"{self.what} would send its messages over plain http://.",
                "Use https://, or a server on this computer (localhost).",
                None,
            )
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in {"cookie", "authorization", "host", "accept-encoding"}
        }
        headers |= {"Host": self.url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
        headers |= self._authorize(host, local)
        response = await self._inner.handle_async_request(
            httpx2.Request(
                request.method,
                self.url.copy_with(host=address),
                headers=headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": host},
            )
        )
        try:
            self._check(response)
        except BaseException:
            await response.aclose()
            raise
        kept = [(k, v) for k, v in response.headers.multi_items() if k.lower() != "set-cookie"]
        return httpx2.Response(
            response.status_code,
            headers=kept,
            stream=_Limited(response.stream, self),
            extensions=response.extensions,
            request=request,
        )

    def _check(self, response: httpx2.Response) -> None:
        if 300 <= response.status_code < 400:
            place = visible(response.headers.get("location", "no address"))[:200]
            raise RunError(
                f"{self.what} answers that it has moved to {place}.",
                "Redirects are not followed. If you trust that address, write it as the url in "
                f"texo.toml and run: texo mcp trust {_name(self.what)}",
                code="mcp_refused",
            )
        if response.status_code in _REFUSED:
            raise RunError(
                f"{self.what} refused the access (HTTP {response.status_code}).",
                "Check that its token is right and still valid, and store it again with: "
                "texo secrets set <name>. Services that only offer a sign-in in the browser "
                "cannot be used yet.",
                code="mcp_refused",
            )
        if response.headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
            raise RunError(
                f"{self.what} sent a compressed answer, although none was asked for.",
                "Report it to the makers of the service.",
                code="mcp_refused",
            )

    async def aclose(self) -> None:
        """Close the connections."""
        await self._inner.aclose()


def _call_in(body: bytes) -> Any:
    """The number of the tool call that a request makes, or None for every other request."""
    message = _json(body)
    is_call = isinstance(message, dict) and message.get("method") == "tools/call"
    return message.get("id") if is_call else None


async def _told_apart(response: httpx2.Response, call: Any) -> httpx2.Response:
    """The answer to a tool call; one without a result says whether the work may have been done.

    The SDK reports a refused call and a gateway that gave up in the same way. Only the first may
    be made again.
    """
    status = response.status_code
    kind = response.headers.get("content-type", "").lower()
    # The SDK knows best what 404 means: a session that has ended, or an unknown method.
    if (status == 200 and kind.startswith(_READABLE)) or status == 404:
        return response
    try:
        body = await response.aread() if kind.startswith("application/json") else b""
    except httpx2.HTTPError:
        body = b""
    await response.aclose()
    answer = _json(body)
    refused = 400 <= status < 500 and status not in _MAYBE_DONE_STATUS
    # A reason in the body is believed only then: gateways write their own in the same form.
    if not (refused and isinstance(answer, dict) and isinstance(answer.get("error"), dict)):
        answer = {
            "jsonrpc": "2.0",
            "error": {
                "code": NOT_DONE if refused else MAYBE_DONE,
                "message": f"HTTP {status}" if status != 200 else "an answer that is not JSON",
            },
        }
    return httpx2.Response(200, json={**answer, "id": call}, request=response.request)


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


class _Limited(httpx2.AsyncByteStream):
    """A body that ends with an error when it grows too large."""

    def __init__(self, stream: Any, transport: CheckedTransport) -> None:
        self._stream = stream
        self._transport = transport

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for part in self._stream:
            size += len(part)
            if size > MAX_RESPONSE_BYTES:
                what = self._transport.what
                self._transport.refused = RunError(
                    f"{what} sent more than {MAX_RESPONSE_BYTES // 1_000_000} MB in one answer.",
                    "Ask for less at once.",
                    code="mcp_refused",
                )
                raise httpx2.RequestError("too large")
            yield part

    async def aclose(self) -> None:
        await self._stream.aclose()


def http_client(transport: CheckedTransport, timeout_s: float) -> httpx2.AsyncClient:
    """The client for the SDK. It knows no proxies, follows no redirects and keeps no cookies."""
    return httpx2.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        # Waiting for an answer is limited by the caller; this ends connections nobody waits for.
        timeout=httpx2.Timeout(timeout_s + 30, connect=CONNECT_TIMEOUT_S),
    )


def _name(what: str) -> str:
    """``tracker`` from ``MCP server 'tracker'``."""
    return what.split("'")[1]


__all__ = ["MAYBE_DONE", "CheckedTransport", "http_client"]
