"""What a tool function may use to reach the outside world, inside its permissions.

A tool function that declares a parameter named ``texo`` receives a ``ToolContext``::

    async def lookup(city: str, texo: ToolContext) -> dict:
        page = await texo.fetch(f"https://api.example.com/weather?city={city}")
        return {"text": page["text"][:2000]}

Every method checks the node's permissions (the flow's and, inside an agent, the agent's) and the
tool's own labels in ``texo.toml``: ``fetch`` needs ``outbound = true`` and
``output_trust = "untrusted"``, ``read_text`` needs ``reads_private = true``. That keeps the
trifecta check honest: a tool cannot reach more than its labels say.

Four ready-made tools use it: ``fetch_url``, ``read_file``, ``read_folder`` and
``write_file``. Register them in ``texo.toml`` as
``function = "texoflow.tools:fetch_url"`` (their labels are fixed).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from texoflow.errors import RunError
from texoflow.security.net import DEFAULT_TIMEOUT_S, fetch
from texoflow.security.permissions import Grant, always_blocked, denied

if TYPE_CHECKING:
    from texoflow.project import ToolConfig
    from texoflow.runtime.context import RunContext

T = TypeVar("T")
MAX_FILE_BYTES = 5_000_000
MAX_FOLDER_FILES = 50
MAX_FOLDER_BYTES = 400_000
TEXT_SUFFIXES = (".md", ".txt")
CONTEXT_PARAMETER = "texo"


class ToolContext:
    """Network, files and secrets for one tool call, inside the node's permissions."""

    def __init__(
        self, ctx: RunContext, grant: Grant, tool: str, config: ToolConfig, node: str | None
    ) -> None:
        self._ctx = ctx
        self._grant = grant
        self._config = config
        self._loop = asyncio.get_running_loop()
        self.tool = tool
        self.node = node
        self._read_secret = False
        self.run_id = ctx.run_id

    def __repr__(self) -> str:
        return f"ToolContext(tool={self.tool!r}, node={self.node!r})"

    def _need(self, ok: bool, what: str, label: str) -> None:
        if not ok:
            denied(
                f"Tool '{self.tool}' {what}, but texo.toml does not label it {label}.",
                f"Add {label} to [tools.{self.tool}] in texo.toml (the trifecta check uses it).",
                self.node,
            )

    # ---------------------------------------------------------------- network

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        max_bytes: int = 1_000_000,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> dict[str, Any]:
        """``{"status", "headers", "text"}`` (plus ``"json"`` when the body is JSON)."""
        self._need(self._config.outbound, "sends requests", "outbound = true")
        self._need(
            self._config.output_trust == "untrusted",
            "returns web content",
            'output_trust = "untrusted"',
        )
        got = await fetch(
            url,
            grant=self._grant,
            resolver=self._ctx.runtime.resolver,
            transport=self._ctx.runtime.http_transport,
            method=method.upper(),
            params=params,
            json_body=json_body,
            headers=headers,
            # Once this tool has read a secret, any request may carry it: https only.
            has_secret=self._read_secret,
            max_bytes=max_bytes,
            timeout_s=timeout_s,
            node=self.node,
            what=f"Tool '{self.tool}'",
        )
        text = got.body.decode(got.encoding, errors="replace")
        result: dict[str, Any] = {"status": got.status, "headers": got.headers, "text": text}
        if "json" in got.headers.get("content-type", ""):
            with contextlib.suppress(json.JSONDecodeError, RecursionError):
                result["json"] = json.loads(text)
        return result

    def fetch_sync(self, url: str, **options: Any) -> dict[str, Any]:
        """``fetch`` for plain (non-async) tool functions, which run in a worker thread."""
        return self._on_loop(self.fetch(url, **options))

    def _on_loop(self, work: Coroutine[Any, Any, T]) -> T:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            work.close()
            raise RunError(
                f"Tool '{self.tool}' called a _sync method from an async function.",
                "Use 'await texo.fetch(...)' in async tools.",
                node=self.node,
            )
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()

    # ---------------------------------------------------------------- files

    def read_text(self, path: str) -> str:
        """A project file the node may read (``permissions.files.read`` or ``.write``)."""
        self._need(self._config.reads_private, "reads files", "reads_private = true")
        real = self._grant.check_file(self._ctx.runtime.project, path, "read", node=self.node)
        if not real.is_file():
            raise RunError(f"File '{path}' does not exist.", "Check the path.", node=self.node)
        if real.stat().st_size > MAX_FILE_BYTES:
            raise RunError(
                f"File '{path}' is larger than {MAX_FILE_BYTES:,} bytes.",
                "Read a smaller file.",
                node=self.node,
            )
        return real.read_text(encoding="utf-8", errors="replace")

    def read_folder(self, folder: str) -> dict[str, Any]:
        """The ``.md`` and ``.txt`` files under a project folder that the node may read.

        Returns ``{"files": [{"path", "text"}], "left_out": n}``. Files outside the
        permissions, links and files that are never available (secrets, run history) are not
        mentioned; ``left_out`` counts the ones dropped to stay within ``MAX_FOLDER_FILES`` and
        ``MAX_FOLDER_BYTES``, since all of this usually goes to a model.
        """
        self._need(self._config.reads_private, "reads files", "reads_private = true")
        project = self._ctx.runtime.project
        base = project.resolve_path(folder.replace("\\", "/"))
        if base is None:
            denied(
                f"Folder '{folder}' is outside the project folder.",
                "Use a folder inside the project, like notes.",
                self.node,
            )
        if not base.is_dir():
            raise RunError(
                f"Folder '{folder}' does not exist.",
                "Check the name; it is relative to the project folder.",
                node=self.node,
            )
        root = project.root.resolve()
        found = _text_files(base, root)
        allowed = [
            (name, path)
            for name, path in found
            if not always_blocked(project, path) and self._grant.allows_file(name, "read")
        ]
        if found and not allowed:  # say which permission is missing, and log it
            self._grant.check_file(project, found[0][0], "read", node=self.node)
        files: list[dict[str, str]] = []
        room = MAX_FOLDER_BYTES
        for name, _ in allowed:
            real = self._grant.check_file(project, name, "read", node=self.node)
            size = real.stat().st_size
            if len(files) == MAX_FOLDER_FILES or size > room:
                continue
            room -= size
            files.append({"path": name, "text": real.read_text(encoding="utf-8", errors="replace")})
        return {"files": files, "left_out": len(allowed) - len(files)}

    def write_text(self, path: str, text: str) -> None:
        """Write a project file the node may write (``permissions.files.write``)."""
        real = self._grant.check_file(self._ctx.runtime.project, path, "write", node=self.node)
        if len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise RunError(
                f"Tool '{self.tool}' tried to write more than {MAX_FILE_BYTES:,} bytes.",
                "Write less at a time.",
                node=self.node,
            )
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_text(text, encoding="utf-8")

    # ---------------------------------------------------------------- secrets

    def secret(self, name: str) -> str:
        """A secret the node may use (``permissions.secrets``). Never return or log it."""
        self._grant.check_secret(name, node=self.node)
        providers = self._ctx.runtime.project.config.providers.values()
        if any(p.secret == name for p in providers):
            denied(
                f"Tool '{self.tool}' asked for '{name}', a model provider's key.",
                "Model keys are only sent to their model provider. Store a separate key for "
                "the tool with: texo secrets set <name>",
                self.node,
            )
        self._read_secret = True
        return self._ctx.secrets.get(name)


def _text_files(base: Path, root: Path) -> list[tuple[str, Path]]:
    """Text files under ``base`` with their project-relative names, in a stable order."""
    found: list[tuple[str, Path]] = []
    for folder, _, names in os.walk(base, followlinks=False):
        for name in names:
            path = Path(folder, name)
            if path.suffix.lower() not in TEXT_SUFFIXES or path.is_symlink():
                continue
            if path.resolve().is_relative_to(root):  # not through a linked folder
                found.append((path.relative_to(root).as_posix(), path))
    return sorted(found)


# -------------------------------------------------------------------- built-in tools


async def fetch_url(url: str, texo: ToolContext) -> dict[str, Any]:
    """Read a web page or API response (text cut at 20,000 characters)."""
    page = await texo.fetch(url)
    return {"status": page["status"], "text": page["text"][:20_000]}


def read_file(path: str, texo: ToolContext) -> dict[str, Any]:
    """Read a text file from the project."""
    return {"path": path, "text": texo.read_text(path)}


def read_folder(folder: str, texo: ToolContext) -> dict[str, Any]:
    """Read the text files (.md, .txt) in a project folder and its sub-folders."""
    return texo.read_folder(folder)


def write_file(path: str, text: str, texo: ToolContext) -> dict[str, Any]:
    """Write a text file in the project."""
    texo.write_text(path, text)
    return {"path": path, "written": len(text)}


__all__ = ["ToolContext", "fetch_url", "read_file", "read_folder", "write_file"]
