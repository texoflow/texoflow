"""One handler per node type (SPEC "Node types in v0.1")."""

from __future__ import annotations

from texoflow.nodes.agent import run_agent_node, run_router
from texoflow.nodes.base import ApprovalPending, Handler, NodeCall, Rejected
from texoflow.nodes.control import (
    run_approval,
    run_branch,
    run_input,
    run_merge,
    run_output,
    run_parallel,
    run_transform,
)
from texoflow.nodes.io import run_http, run_tool
from texoflow.nodes.llm import run_llm
from texoflow.nodes.repeat import run_loop, run_map

HANDLERS: dict[str, Handler] = {
    "agent": run_agent_node,
    "router": run_router,
    "llm": run_llm,
    "tool": run_tool,
    "http": run_http,
    "branch": run_branch,
    "merge": run_merge,
    "parallel": run_parallel,
    "map": run_map,
    "loop": run_loop,
    "transform": run_transform,
    "human_approval": run_approval,
    "input": run_input,
    "output": run_output,
}

__all__ = ["HANDLERS", "ApprovalPending", "Handler", "NodeCall", "Rejected"]
