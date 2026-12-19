"""Texo Flow: weave AI agents into secure, auditable workflows.

::

    from texoflow import load

    flow = load("workflows/support_triage.flow.yaml")
    result = flow.run(ticket="I was charged twice this month")

The public names are imported on first use, so ``import texoflow`` stays fast.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from texoflow._version import __version__

if TYPE_CHECKING:
    from texoflow.agents import Agent, AgentResult
    from texoflow.errors import CompileError, RunError, SpecError, TexoError
    from texoflow.workflow import NodeResult, RunResult, Workflow, load

_LAZY = {
    "load": "texoflow.workflow",
    "Workflow": "texoflow.workflow",
    "RunResult": "texoflow.workflow",
    "NodeResult": "texoflow.workflow",
    "Agent": "texoflow.agents",
    "AgentResult": "texoflow.agents",
    "TexoError": "texoflow.errors",
    "SpecError": "texoflow.errors",
    "CompileError": "texoflow.errors",
    "RunError": "texoflow.errors",
}

__all__ = [
    "Agent",
    "AgentResult",
    "CompileError",
    "NodeResult",
    "RunError",
    "RunResult",
    "SpecError",
    "TexoError",
    "Workflow",
    "__version__",
    "load",
]


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'texoflow' has no attribute {name!r}")
    import importlib  # noqa: PLC0415

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
