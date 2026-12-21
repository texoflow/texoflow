"""News for open Studio pages: file changes and run progress, sent as Server-Sent Events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

QUEUE_SIZE = 1_000
MAX_LISTENERS = 32
HEARTBEAT_S = 15.0


class Hub:
    """Passes each event to every open page.

    A page that stops reading is disconnected once its queue is full; the browser reconnects and
    the page loads the current state again, so no event is ever silently missing.
    """

    def __init__(self) -> None:
        self._listeners: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._closed = False

    @property
    def listeners(self) -> int:
        return len(self._listeners)

    @property
    def full(self) -> bool:
        return self._closed or len(self._listeners) >= MAX_LISTENERS

    def publish(self, event: dict[str, Any]) -> None:
        for queue in list(self._listeners):
            if queue.qsize() >= QUEUE_SIZE:
                self._drop(queue)
            else:
                queue.put_nowait(event)

    def close(self) -> None:
        """End every open stream, so the server can stop at once."""
        self._closed = True
        for queue in list(self._listeners):
            self._drop(queue)

    def _drop(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._listeners.discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    async def stream(self) -> AsyncIterator[str]:
        """The events from now on, in SSE format, with a comment every few seconds."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        if self.full:
            return
        self._listeners.add(queue)
        try:
            yield "retry: 1000\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), HEARTBEAT_S)
                except TimeoutError:
                    yield ": still here\n\n"
                    continue
                if event is None:
                    return
                yield sse(event)
        finally:
            self._listeners.discard(queue)


def sse(event: dict[str, Any]) -> str:
    """One event. ASCII-escaped JSON has no line breaks, so a value cannot forge an event."""
    return f"data: {json.dumps(event, ensure_ascii=True, default=str)}\n\n"
