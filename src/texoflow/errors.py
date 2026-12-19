"""User-facing errors.

Every error says what went wrong and how to fix it, and where (file, line, node) when known.
The CLI and the Studio both render these, so the wording is the same everywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Diagnostic:
    """One problem found in a flow or agent file."""

    message: str
    fix: str = ""
    severity: Severity = "error"
    code: str = "invalid"
    file: Path | None = None
    line: int | None = None
    node: str | None = None

    def render(self) -> str:
        """Plain-text form: ``file:line: [node] message`` then ``Fix: ...``."""
        where = ""
        if self.file is not None:
            where = f"{self.file.as_posix()}"
            if self.line is not None:
                where += f":{self.line}"
            where += ": "
        node = f"node '{self.node}': " if self.node else ""
        text = f"{where}{self.severity}: {node}{self.message}"
        if self.fix:
            text += f"\n  Fix: {self.fix}"
        return text


class TexoError(Exception):
    """Base class for all Texo Flow errors shown to users."""

    def __init__(
        self,
        message: str,
        fix: str = "",
        *,
        file: Path | None = None,
        line: int | None = None,
        node: str | None = None,
        code: str = "error",
    ) -> None:
        self.diagnostic = Diagnostic(
            message=message, fix=fix, file=file, line=line, node=node, code=code
        )
        super().__init__(self.diagnostic.render())

    @property
    def message(self) -> str:
        return self.diagnostic.message

    @property
    def fix(self) -> str:
        return self.diagnostic.fix


class SpecError(TexoError):
    """A flow, agent, layout or project file could not be read or is not valid.

    ``diagnostics`` lists every problem found, not just the first.
    """

    def __init__(self, diagnostics: list[Diagnostic]) -> None:
        if not diagnostics:
            raise ValueError("SpecError needs at least one diagnostic")
        self.diagnostics = diagnostics
        first = diagnostics[0]
        super().__init__(
            first.message,
            first.fix,
            file=first.file,
            line=first.line,
            node=first.node,
            code=first.code,
        )
        # Show every problem in the exception text, not just the first.
        self.args = ("\n".join(d.render() for d in diagnostics),)

    def __str__(self) -> str:
        return str(self.args[0])


class CompileError(SpecError):
    """A workflow is well-formed but cannot run (bad references, types, permissions...)."""


class ExprError(TexoError):
    """A branch, loop or router expression is not allowed or failed to evaluate."""
