"""User-facing errors.

Every error says what went wrong and how to fix it, and where (file, line, node) when known.
The CLI and the Studio both render these, so the wording is the same everywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from texoflow.security.redact import redact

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

    def __post_init__(self) -> None:
        # Errors are shown, logged and saved: no secret value may ever be part of one.
        object.__setattr__(self, "message", redact(self.message))
        object.__setattr__(self, "fix", redact(self.fix))
        if self.node is not None:
            object.__setattr__(self, "node", redact(self.node))

    def render(self) -> str:
        """As plain text: ``file:line: error: node 'x': message``, then ``Fix: ...``."""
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


class RunError(TexoError):
    """A run failed: a node raised, a limit was reached, or a check refused a call.

    ``retryable`` errors (timeouts, rate limits, flaky tools) are retried when the node has
    ``retry:``; the others fail the node at once.
    """

    def __init__(
        self,
        message: str,
        fix: str = "",
        *,
        node: str | None = None,
        code: str = "run",
        retryable: bool = False,
        model_message: str | None = None,
    ) -> None:
        super().__init__(message, fix, node=node, code=code)
        self.retryable = retryable
        self.model_message = model_message
        """What an agent's model may be told, when ``message`` holds text from outside code."""


class BudgetError(RunError):
    """A cost, step or time limit was reached. Never retried."""

    def __init__(self, message: str, fix: str = "", *, node: str | None = None) -> None:
        super().__init__(message, fix, node=node, code="budget")


class PermissionDenied(RunError):  # noqa: N818 - reads naturally at the raise site
    """A call outside what the flow, node or agent declared. Never retried."""

    def __init__(self, message: str, fix: str = "", *, node: str | None = None) -> None:
        super().__init__(message, fix, node=node, code="permission")


class OutcomeUnknown(RunError):  # noqa: N818 - reads naturally at the raise site
    """A call went out, and nobody knows whether it took effect.

    It ends the step at once: no retry, no fallback model, and no model that is told about it and
    asks again. Any of those could do the same thing twice.
    """

    def __init__(self, message: str, fix: str = "", *, node: str | None = None) -> None:
        super().__init__(message, fix, node=node, code="outcome_unknown")


class ToolUnusable(RunError):  # noqa: N818 - reads naturally at the raise site
    """A tool cannot be used in this run, and nothing a model does can change that.

    Its server is not trusted, has changed or does not start. An agent stops with it, instead of
    being told and working around it.
    """


class AnsweredWithError(RunError):
    """The tool of an MCP server ran and answered that it failed.

    ``answer`` is the server's text. A model may read it, marked as untrusted, and try something
    else; a tool step fails with it.
    """

    def __init__(
        self, message: str, fix: str, *, node: str | None, answer: str, retryable: bool = True
    ) -> None:
        super().__init__(message, fix, node=node, code="tool_failed", retryable=retryable)
        self.answer = answer
