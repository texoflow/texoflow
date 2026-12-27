"""What a tool function may use to reach the outside world, inside its permissions.

A tool function that declares a parameter named ``texo`` receives a ``ToolContext``::

    async def lookup(city: str, texo: ToolContext) -> dict:
        page = await texo.fetch(f"https://api.example.com/weather?city={city}")
        return {"text": page["text"][:2000]}

Every method checks the node's permissions (the flow's and, inside an agent, the agent's) and the
tool's own labels in ``texo.toml``: ``fetch`` needs ``outbound = true`` and
``output_trust = "untrusted"``, ``read_text`` and ``secret`` need ``reads_private = true``. That
keeps the trifecta check honest: a tool cannot reach more than its labels say. After a tool has
read a stored secret, ``fetch`` only reaches hosts that secret may go to.

Four ready-made tools use it: ``fetch_url``, ``read_file``, ``read_folder`` and
``write_file``. Register them in ``texo.toml`` as
``function = "texoflow.tools:fetch_url"`` (their labels are fixed).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections import deque
from collections.abc import Coroutine
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar

from texoflow.errors import RunError, TexoError
from texoflow.runtime.values import ensure_json
from texoflow.security.net import DEFAULT_TIMEOUT_S, fetch
from texoflow.security.permissions import (
    DEPENDENCY_FOLDERS,
    Grant,
    always_blocked,
    denied,
    is_provider_key,
)
from texoflow.security.redact import redact_value
from texoflow.spec.common import names_text_file
from texoflow.spec.yamlio import AGENT_SUFFIX, FLOW_SUFFIX, load_agent, load_flow

if TYPE_CHECKING:
    from texoflow.project import ToolConfig
    from texoflow.runtime.context import RunContext

T = TypeVar("T")
MAX_FILE_BYTES = 5_000_000
MAX_FOLDER_FILES = 50
MAX_FOLDER_BYTES = 400_000
MAX_FOLDER_ENTRIES = 10_000
"""Files and folders ``read_folder`` looks at: it runs in a thread that cannot be stopped."""
TEXT_SUFFIXES = (".md", ".txt")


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
        # Names of the secrets this tool has read. A list: appending is safe from any thread.
        self._secrets_read: list[str] = []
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
            # Once this tool has read a secret, any request may carry it: https only, and only
            # to hosts every one of those secrets may go to.
            has_secret=bool(self._secrets_read),
            authorize=self._check_secrets,
            max_bytes=max_bytes,
            timeout_s=timeout_s,
            node=self.node,
            what=f"Tool '{self.tool}'",
        )
        text = got.body.decode(got.encoding, errors="replace")
        result: dict[str, Any] = {"status": got.status, "headers": got.headers, "text": text}
        if "json" in got.headers.get("content-type", ""):
            with contextlib.suppress(ValueError, RecursionError):
                result["json"] = json.loads(text.removeprefix("\ufeff"))
        plain = ensure_json(result, f"The response to tool '{self.tool}'", outside=True)
        masked: dict[str, Any] = redact_value(plain)  # a server may send back the key it got
        return masked

    def _check_secrets(self, host: str, local: bool) -> dict[str, str]:
        """No headers to add: the tool placed its secrets itself, so each is only checked."""
        why = f"Tool '{self.tool}' has read it, so any request the tool sends may carry it."
        for name in sorted(set(self._secrets_read)):
            self._ctx.secrets.check_host(name, host, local=local, node=self.node, why=why)
        return {}

    def fetch_sync(self, url: str, **options: Any) -> dict[str, Any]:
        """``fetch`` for plain (non-async) tool functions, which run in a worker thread."""
        return self._on_loop(self.fetch(url, **options))

    def _on_loop(self, work: Coroutine[Any, Any, T]) -> T:
        """Do async work for a plain tool function, which waits for it in its own thread."""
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
        try:
            future = asyncio.run_coroutine_threadsafe(work, self._loop)
        except RuntimeError:  # the loop is closed
            work.close()
            raise self._run_ended() from None
        while True:
            try:
                return future.result(timeout=1)
            except TimeoutError:
                if future.done():
                    raise
                if self._loop.is_closed():  # nobody will ever answer: do not wait forever
                    work.close()
                    raise self._run_ended() from None

    def _run_ended(self) -> RunError:
        return RunError(
            f"Tool '{self.tool}' asked for a web page after its run had ended.",
            "Raise the timeout of the step or the workflow, or make the tool faster.",
            node=self.node,
        )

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
        ``MAX_FOLDER_BYTES``, since all of this usually goes to a model. Dot folders and
        installed packages inside the folder are skipped. When the folder holds more than
        ``MAX_FOLDER_ENTRIES`` files and folders, the rest is not looked at and ``"stopped"``
        says so.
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
        found, complete = _text_files(base, root)
        names = [name for name, path in found if not always_blocked(project, path)]
        allowed = [name for name in names if self._grant.allows_file(name, "read")]
        stopped = (
            ""
            if complete
            else f"Only the first {MAX_FOLDER_ENTRIES:,} files and folders in it were looked at. "
            "Name a smaller folder to see the rest."
        )
        if names and not allowed:
            self._deny_folder(base.relative_to(root).as_posix(), names[0], stopped)
        files: list[dict[str, str]] = []
        room = MAX_FOLDER_BYTES
        for name in allowed:
            if len(files) == MAX_FOLDER_FILES:
                break
            real = self._grant.check_file(project, name, "read", node=self.node)
            size = real.stat().st_size
            if size > room:
                continue
            room -= size
            files.append({"path": name, "text": real.read_text(encoding="utf-8", errors="replace")})
        result: dict[str, Any] = {"files": files, "left_out": len(allowed) - len(files)}
        return {**result, "stopped": stopped} if stopped else result

    def _deny_folder(self, folder: str, example: str, stopped: str) -> NoReturn:
        """Say which permission is missing. Names the folder only: this goes to the model."""
        label = self._grant.refuses_read(example)
        pattern = "**" if folder == "." else folder
        denied(
            f"The {label} may not read '{folder}/': no text file in it is in "
            "permissions.files.read." + (f" {stopped}" if stopped else ""),
            f"Add '{pattern}' (or some of its files) to permissions.files.read of the {label}.",
            self.node,
        )

    def write_text(self, path: str, text: str) -> None:
        """Write a project file the node may write (``permissions.files.write``)."""
        real = self._grant.check_file(
            self._ctx.runtime.project, path, "write", node=self.node, prompts=self._prompt_files()
        )
        if len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise RunError(
                f"Tool '{self.tool}' tried to write more than {MAX_FILE_BYTES:,} bytes.",
                "Write less at a time.",
                node=self.node,
            )
        real.parent.mkdir(parents=True, exist_ok=True)
        # Line ends of Windows in the text stay as they are: written again, \r\n becomes \r\r\n.
        real.write_text(text, encoding="utf-8", newline="" if "\r" in text else None)

    def _prompt_files(self) -> set[str]:
        """Prompt and instructions files of the project: writing one would steer a later call,
        in this run or in the next run of another workflow."""
        runtime = self._ctx.runtime
        names = set(runtime.prompt_files)
        root = runtime.project.root
        for folder, suffix in (("workflows", FLOW_SUFFIX), ("agents", AGENT_SUFFIX)):
            for path in root.joinpath(folder).rglob(f"*{suffix}"):
                with contextlib.suppress(OSError):  # removed just now
                    stat = path.stat()
                    names |= _prompts_named_in(path, stat.st_mtime_ns, stat.st_size)
        return names

    # ---------------------------------------------------------------- secrets

    def secret(self, name: str) -> str:
        """A secret the node may use (``permissions.secrets``). Never return or log it.

        From then on ``fetch`` refuses hosts this secret was not stored for.
        """
        self._grant.check_secret(name, node=self.node)
        if is_provider_key(self._ctx.runtime.project, name):
            denied(
                f"Tool '{self.tool}' asked for '{name}', a model provider's key.",
                "Model keys are only sent to their model provider. Store a separate key for "
                "the tool with: texo secrets set <name>",
                self.node,
            )
        # What an authenticated request returns is private data, like a file.
        self._need(self._config.reads_private, "reads a secret", "reads_private = true")
        self._secrets_read.append(name)  # before the value is out, for tools using threads
        return self._ctx.secrets.get(name)


@lru_cache(maxsize=512)
def _prompts_named_in(path: Path, _changed: int, _size: int) -> frozenset[str]:
    """The files a workflow or agent file uses as prompts, at any depth.

    A file with mistakes in it cannot run, so it has none. The time and size make a changed file
    be read again.
    """
    try:
        document = load_flow(path) if path.name.endswith(FLOW_SUFFIX) else load_agent(path)
    except (TexoError, OSError):
        return frozenset()
    names: set[str] = set()
    waiting: list[Any] = [document.model.model_dump()]
    while waiting:
        item = waiting.pop()
        if isinstance(item, dict):
            waiting += item.values()
            for key in ("prompt", "system", "instructions"):
                text = item.get(key)
                if isinstance(text, str) and names_text_file(text):
                    names.add(text.strip())
        elif isinstance(item, list):
            waiting += item
    return frozenset(names)


def _text_files(base: Path, root: Path) -> tuple[list[tuple[str, Path]], bool]:
    """Text files under ``base`` with their project-relative names, in a stable order.

    Also says whether everything was looked at: the walk goes level by level, skips links, dot
    folders and installed packages, and stops after ``MAX_FOLDER_ENTRIES`` files and folders.
    """
    found: list[tuple[str, Path]] = []
    waiting = deque([base])
    seen = 0
    while waiting:
        folder = waiting.popleft()
        if folder.resolve() != folder:  # a link that is_dir() does not report (a junction)
            continue
        with contextlib.suppress(OSError), os.scandir(folder) as entries:
            for entry in entries:
                if seen == MAX_FOLDER_ENTRIES:
                    return sorted(found), False
                seen += 1
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if not (entry.name.startswith(".") or entry.name.lower() in DEPENDENCY_FOLDERS):
                        waiting.append(path)
                elif path.suffix.lower() in TEXT_SUFFIXES and entry.is_file(follow_symlinks=False):
                    found.append((path.relative_to(root).as_posix(), path))
    return sorted(found), True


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
