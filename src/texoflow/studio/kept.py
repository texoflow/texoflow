"""The project's files as the Studio last read them.

The page asks for workflows and agents again after every change, and reading YAML with its comments
and line numbers is slow. So a file is only parsed again when its text is no longer the same.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from typing import Any, TypeVar

from texoflow.errors import Diagnostic, SpecError
from texoflow.spec.agent import AgentSpec
from texoflow.spec.flow import FlowSpec
from texoflow.spec.yamlio import Document, load_agent, load_flow, read_text

M = TypeVar("M", FlowSpec, AgentSpec)

MAX_KEPT = 256
"""How many files are kept. The 72 small ones that were measured took 2 MB of memory."""


class KeptFiles:
    """Workflows and agents to look at. What it returns is shared, so it must not be changed.

    Runs and saves do not use this: they load their files themselves.
    """

    def __init__(self) -> None:
        self._files: OrderedDict[Path, tuple[str, Document[Any] | list[Diagnostic]]] = OrderedDict()
        self._lock = Lock()  # requests are answered in several threads

    def flow(self, path: Path) -> Document[FlowSpec]:
        """The same as ``load_flow``."""
        return self._load(load_flow, path)

    def agent(self, path: Path) -> Document[AgentSpec]:
        """The same as ``load_agent``."""
        return self._load(load_agent, path)

    def _load(self, load: Callable[[Path, str], Document[M]], path: Path) -> Document[M]:
        """The file as it is now, parsed at most once for each version of its text."""
        text = read_text(path)
        with self._lock:
            before = self._files.get(path)
        if before is not None and before[0] == text:
            found = before[1]
        else:
            try:
                found = load(path, text)
            except SpecError as error:
                found = error.diagnostics
        with self._lock:
            self._files[path] = (text, found)
            self._files.move_to_end(path)
            if len(self._files) > MAX_KEPT:
                self._files.popitem(last=False)
        if isinstance(found, list):
            raise SpecError(found)  # a new one each time: an error collects where it has been
        return found


__all__ = ["KeptFiles"]
