"""The model servers on this computer, for ``texo doctor``: is one there, and what does it have?

Only this computer is ever asked, and nothing is sent but the question: no key, no cookies, no
way through a proxy, no redirect that is followed. What a server says is compared and counted,
and never shown as it is.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from texoflow.errors import RunError
from texoflow.security.net import Fetched, fetch, system_resolver
from texoflow.security.permissions import Grant, denied
from texoflow.spec.common import Permissions

TIME_LIMIT_S = 2.0
"""For one question. A server on this computer answers at once, or something is wrong."""
MAX_ANSWER_BYTES = 2_000_000
SHORT_CONTEXT = 4_096
"""What Ollama gives a model where graphics memory is short: a few pages, instructions included."""


@dataclass(frozen=True)
class Server:
    """What was found at one address."""

    running: bool = False
    is_ollama: bool = False
    pulled: frozenset[str] | None = None
    """The models Ollama has, by ``full_name``; None if it did not say."""
    contexts: Mapping[str, int] = field(default_factory=dict)
    """The models Ollama has in memory, by ``full_name``, and how many tokens each can see."""


def origin(base_url: str) -> str:
    """The server of a ``base_url``: Ollama's own API is next to ``/v1``, not below it."""
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def full_name(model: str) -> str:
    """A model's name the way Ollama lists it: without a tag, ``:latest`` is meant."""
    name = model.casefold().removeprefix("registry.ollama.ai/").removeprefix("library/")
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def ask_all(origins: Iterable[str]) -> dict[str, Server]:
    """What answers at each of these addresses, all asked at the same time."""

    async def ask_them(wanted: list[str]) -> dict[str, Server]:
        return dict(zip(wanted, await asyncio.gather(*map(ask, wanted)), strict=True))

    wanted = sorted(set(origins))
    return asyncio.run(ask_them(wanted)) if wanted else {}


async def ask(server: str) -> Server:
    """What answers at ``server``, such as ``http://127.0.0.1:11434``."""
    host = urlsplit(server).hostname or ""
    addresses = [host]
    if host == "localhost":  # 127.0.0.1, ::1 or both, and a server may listen at one of them only
        try:
            addresses = await asyncio.wait_for(system_resolver(host, 80), TIME_LIMIT_S)
        except (OSError, TimeoutError):
            return Server()
    found = await asyncio.gather(*(_ask_at(server, a) for a in dict.fromkeys(addresses)))
    return next((s for s in found if s.running), Server())


async def _ask_at(server: str, address: str) -> Server:
    """What answers at one address of a server: nothing, some server, or Ollama with its models."""
    version = await _get(f"{server}/api/version", address)
    if version is None:
        return Server()
    if not isinstance(_content(version).get("version"), str):
        return Server(running=True)
    tags, loaded = await asyncio.gather(
        _get(f"{server}/api/tags", address), _get(f"{server}/api/ps", address)
    )
    pulled = _models(tags)
    contexts = {
        name: size
        for name, model in (_models(loaded) or {}).items()
        if isinstance(size := model.get("context_length"), int) and size > 0
    }
    return Server(
        running=True,
        is_ollama=True,
        pulled=None if pulled is None else frozenset(pulled),
        contexts=contexts,
    )


async def _get(url: str, address: str) -> Fetched | None:
    """The answer to one question, or None if nothing answered."""
    host = urlsplit(url).hostname or ""

    async def known(_host: str, _port: int) -> list[str]:
        return [address]

    def only_here(asked: str, here: bool) -> Mapping[str, str]:
        if not here:  # "localhost" can be made to mean another computer
            denied(
                f"texo doctor may not reach {asked}: it is not on this computer.",
                f"Check what {asked} stands for in this computer's hosts file.",
                None,
            )
        return {}

    # Not checked as a file's hosts are, which cannot name ::1.
    permissions = Permissions.model_construct(network=[host], private_network=True)
    try:
        return await fetch(
            url,
            grant=Grant.of(permissions, "texo doctor"),
            resolver=known,
            authorize=only_here,
            max_bytes=MAX_ANSWER_BYTES,
            timeout_s=TIME_LIMIT_S,
            any_status=True,
            what="texo doctor",
        )
    except RunError as exc:
        # Too long, or packed in an unknown way: no answer to use, but somebody is there.
        there = exc.diagnostic.code in {"http", "too_large"} and not exc.retryable
        return Fetched(0, {}, b"", "utf-8") if there else None


def _content(answer: Fetched | None) -> dict[str, Any]:
    """The JSON object in an answer; empty if there is none."""
    if answer is None or answer.status != 200:
        return {}
    try:
        data = json.loads(answer.body)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _models(answer: Fetched | None) -> dict[str, dict[str, Any]] | None:
    """The models an answer lists, by name; None if it has no such list."""
    content = _content(answer)
    if "models" not in content:
        return None
    listed = content["models"] if isinstance(content["models"], list) else []
    return {
        full_name(model["name"]): model
        for model in listed
        if isinstance(model, dict) and isinstance(model.get("name"), str)
    }


__all__ = ["SHORT_CONTEXT", "TIME_LIMIT_S", "Server", "ask", "ask_all", "full_name", "origin"]
