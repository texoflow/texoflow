"""Tells open pages when project files change, whoever changed them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from watchfiles import Change, awatch

from texoflow.project import CONFIG_NAME
from texoflow.security.redact import log
from texoflow.spec.yamlio import AGENT_SUFFIX, FLOW_SUFFIX, LAYOUT_SUFFIX

FOLDERS = ("agents", "workflows", "prompts", ".agents")
RETRY_S = 2.0
DEBOUNCE_MS = 200
Publish = Callable[[dict[str, Any]], None]


def describe(root: Path, changes: set[tuple[Change, str]]) -> dict[str, Any] | None:
    """What a set of changes means for the page, or None when nothing it shows changed."""
    flows: set[str] = set()
    agents: set[str] = set()
    config = prompts = False
    for change, text in changes:
        path = Path(text)
        if not path.is_relative_to(root) or path == root:
            continue
        folder, *rest = path.relative_to(root).parts
        name = path.name
        if not rest:
            # texo.toml itself, or one of our folders came or went: load everything again.
            config = config or folder == CONFIG_NAME or _folder_changed(root, change, path)
        elif folder in {"prompts", ".agents"}:
            prompts = prompts or not name.endswith(".tmp")
        elif folder == "agents" and name.endswith(AGENT_SUFFIX):
            agents.add(name.removesuffix(AGENT_SUFFIX))
        elif folder == "workflows" and name.endswith((FLOW_SUFFIX, LAYOUT_SUFFIX)):
            flows.add(name.removesuffix(FLOW_SUFFIX).removesuffix(LAYOUT_SUFFIX))
    if not (flows or agents or config or prompts):
        return None
    return {
        "type": "files",
        "flows": sorted(flows),
        "agents": sorted(agents),
        "config": config,
        "prompts": prompts,
    }


def _folder_changed(root: Path, change: Change, path: Path) -> bool:
    return change is not Change.modified and path.parent == root and path.name in FOLDERS


async def watch(root: Path, publish: Publish, stop: asyncio.Event) -> None:
    """Watch texo.toml and the project folders until ``stop`` is set.

    The root itself is watched without its subfolders (a project may hold a large
    ``node_modules``); when one of our folders is created or removed, watching starts over.
    """
    root = root.resolve()
    while not stop.is_set():
        # Not through links: a cloned project could have this computer's whole disk watched.
        folders = [
            root / name
            for name in FOLDERS
            if (root / name).is_dir() and (root / name).resolve().is_relative_to(root)
        ]
        restart = asyncio.Event()
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(_follow(root, [root], publish, stop, restart, recursive=False))
                if folders:
                    group.create_task(
                        _follow(root, folders, publish, stop, restart, recursive=True)
                    )
        except* (OSError, RuntimeError) as failure:
            kinds = ", ".join(type(e).__name__ for e in failure.exceptions)
            log.warning("texoflow: watching files failed (%s); trying again", kinds)
            await _pause(stop, RETRY_S)


async def _follow(
    root: Path,
    paths: list[Path],
    publish: Publish,
    stop: asyncio.Event,
    restart: asyncio.Event,
    *,
    recursive: bool,
) -> None:
    """Publish the changes under ``paths`` until the Studio stops or watching starts over."""
    ended = _AnySet(stop, restart)
    changes_seen = awatch(*paths, recursive=recursive, stop_event=ended, debounce=DEBOUNCE_MS)
    async for changes in changes_seen:
        event = describe(root, changes)
        if event is not None:
            publish(event)
        if any(_folder_changed(root, change, Path(path)) for change, path in changes):
            restart.set()


class _AnySet:
    """Looks like an event to watchfiles; set once any of ``events`` is."""

    def __init__(self, *events: asyncio.Event) -> None:
        self._events = events
        self._own = False

    def is_set(self) -> bool:
        return self._own or any(e.is_set() for e in self._events)

    def set(self) -> None:
        """Called by watchfiles when its task is cancelled."""
        self._own = True


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        return
