"""HTTP connections for an adapter that is used by one event loop after another.

Imported only by ``safe_client``: httpx2 comes with the provider SDKs, not with the core package.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from typing import NamedTuple

import httpx2


class _Open(NamedTuple):
    """One event loop's connections, and the generator that closes them."""

    transport: httpx2.AsyncHTTPTransport
    closer: AsyncGenerator[None, None]


async def _close_at_loop_end(transport: httpx2.AsyncHTTPTransport) -> AsyncGenerator[None, None]:
    """Closes ``transport`` when closed itself, which asyncio does before a loop ends.

    ``asyncio.run()`` closes every started async generator (``loop.shutdown_asyncgens()``) while
    the loop still works; afterwards the connections could no longer be closed cleanly.
    """
    try:
        yield
    finally:
        await transport.aclose()


class PerLoopTransport(httpx2.AsyncBaseTransport):
    """Keeps separate connections for each event loop, and closes them when that loop ends.

    A connection only works on the loop that opened it, and every ``run()`` starts a new loop.
    Requests on the same loop share connections. Settings come from here, never the environment.
    """

    def __init__(self) -> None:
        self._ssl = httpx2.create_ssl_context(trust_env=False)
        self._open: dict[asyncio.AbstractEventLoop, _Open] = {}

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        loop = asyncio.get_running_loop()
        current = self._open.get(loop)
        if current is None:
            for other in list(self._open):  # a copy: another thread may be adding its own loop
                if other.is_closed():
                    self._open.pop(other, None)
            transport = httpx2.AsyncHTTPTransport(verify=self._ssl, trust_env=False)
            current = self._open[loop] = _Open(transport, _close_at_loop_end(transport))
            await anext(current.closer)  # asyncio closes only generators that have started
        return await current.transport.handle_async_request(request)

    async def aclose(self) -> None:
        """Close the connections of every loop."""
        current = self._open.pop(asyncio.get_running_loop(), None)
        # Connections of another loop cannot be closed from this one. asyncio closes a generator
        # nobody refers to any more on its own loop; a loop that has ended already did.
        self._open.clear()
        if current is not None:
            await current.transport.aclose()
            with contextlib.suppress(RuntimeError):  # the loop is ending and is closing it already
                await current.closer.aclose()
