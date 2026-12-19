"""A mock HTTP server for the provider SDKs: records each request, answers from a queue."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from texoflow.providers._sdk import safe_client

Answer = dict[str, Any] | httpx2.Response | Exception


class Server:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests: list[httpx2.Request] = []

    def answer(self, *answers: Answer) -> Server:
        self.answers += answers
        return self

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.answers:
            return httpx2.Response(500, json={"error": "no answer queued"})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer
        return httpx2.Response(200, json=answer)

    @property
    def body(self) -> dict[str, Any]:
        """The JSON body of the last request."""
        return json.loads(self.requests[-1].content)

    def client(self) -> httpx2.AsyncClient:
        """The adapters' own locked-down client, talking to this mock server."""
        client: httpx2.AsyncClient = safe_client(30, transport=httpx2.MockTransport(self.handle))
        return client


@pytest.fixture
def server() -> Server:
    return Server()


Build = Callable[..., Any]
