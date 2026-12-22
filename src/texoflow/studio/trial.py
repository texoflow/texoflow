"""Model calls the Studio makes for the person: "Try it" on one agent, and drafting a new agent.

Both go through ``Agent``, so the project's providers, keys, limits and masking apply exactly as
in ``texo agents try``. Only one runs at a time: each costs money, and a second press of the
button while the first is working is almost always a mistake.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

from texoflow.agents.agent import Agent
from texoflow.errors import TexoError
from texoflow.spec.agent import THREAD_COLOURS
from texoflow.studio.workspace import ConflictError, Workspace

TRY_SECONDS = 300
"""A try ends after this, whatever the agent's own limits say."""
DRAFT_ALIASES = ("smart", "fast")
"""Model aliases tried in order for drafting; otherwise the project's first model."""
_AGENT_OPTIONS = ("provider", "providers", "tools", "secrets")

DRAFT_TASK = (
    "Write the definition of one AI agent from the person's description. The agent will run "
    "inside a workflow tool, with a model and, optionally, tools from the list given."
)
DRAFT_INSTRUCTIONS = """You design agents for Texo Flow. From the description you are given,
fill in every field:

- name: two or three words, sentence case, no quotes.
- description: one sentence saying what the agent does, shown on its card and read by routers.
- task: what the agent must produce each time it runs, in one or two sentences.
- instructions: the agent's system prompt. Plain, specific rules; no greetings.
- tools: names from the list of available tools that the agent needs. Use an empty list if none
  fits; never invent a tool.
- color: one of {colours}.

Available tools:
{tools}
"""


class Trials:
    def __init__(self, workspace: Workspace, load_options: Mapping[str, Any] | None = None) -> None:
        self.workspace = workspace
        self._options = {k: v for k, v in (load_options or {}).items() if k in _AGENT_OPTIONS}
        self._busy = asyncio.Lock()

    async def try_agent(self, agent_id: str, value: Any) -> dict[str, Any]:
        """Run one library agent once and say what it took."""
        path = await asyncio.to_thread(self.workspace.agent_path, agent_id)
        async with self._slot():
            project = await asyncio.to_thread(self.workspace.project)
            agent = await asyncio.to_thread(Agent.load, path, project=project, **self._options)
            started = time.perf_counter()
            try:
                async with asyncio.timeout(TRY_SECONDS):
                    result = await agent.arun(value)
            except TimeoutError:
                raise TexoError(
                    f"The agent was still working after {TRY_SECONDS // 60} minutes, so it was "
                    "stopped.",
                    "Lower its max_steps, or try a shorter input.",
                    code="too_slow",
                ) from None
            return {
                "output": result.output,
                "steps": result.steps,
                "cost_usd": result.cost_usd,
                "seconds": round(time.perf_counter() - started, 3),
                "tool_calls": [
                    {"name": call.get("tool") or call.get("agent"), "ok": bool(call.get("ok"))}
                    for call in result.tool_calls
                ],
                "untrusted": result.untrusted,
            }

    async def draft_agent(self, description: str) -> dict[str, Any]:
        """Fields for a new agent, from a description. Returned for review, never saved."""
        project = await asyncio.to_thread(self.workspace.project)
        models = project.config.models
        alias = next((a for a in DRAFT_ALIASES if a in models), next(iter(models), None))
        if alias is None:
            raise TexoError(
                "Drafting needs a model, and this project has none.",
                'Add one under [models] in texo.toml, for example smart = "openai:gpt-5.4".',
                code="no_model",
            )
        tools = project.config.tools
        listed = "\n".join(f"- {name}: {tool.description}" for name, tool in tools.items())
        drafter = Agent(
            name="Agent drafter",
            description="Drafts agent definitions from a description.",
            task=DRAFT_TASK,
            model=alias,
            instructions=DRAFT_INSTRUCTIONS.format(
                colours=", ".join(THREAD_COLOURS), tools=listed or "(none)"
            ),
            output_schema={
                "name": {"type": "string"},
                "description": {"type": "string"},
                "task": {"type": "string"},
                "instructions": {"type": "string"},
                "tools": {"type": "array", "items": {"type": "string"}},
                "color": {"enum": list(THREAD_COLOURS)},
            },
            limits={"max_steps": 2},
            project=project,
            **self._options,
        )
        async with self._slot():
            started = time.perf_counter()
            result = await drafter.arun(description)
        answer = result.output if isinstance(result.output, dict) else {}
        wanted = [t for t in answer.get("tools") or [] if isinstance(t, str)]
        draft = {
            "name": _clip(answer.get("name"), 80) or "New agent",
            "description": _clip(answer.get("description"), 500),
            "task": _clip(answer.get("task"), 2_000),
            "instructions": _clip(answer.get("instructions"), 20_000),
            "model": alias,
            "tools": [t for t in wanted if t in tools],
            "color": answer.get("color") if answer.get("color") in THREAD_COLOURS else "indigo",
        }
        return {
            "draft": draft,
            "left_out": [t for t in wanted if t not in tools][:20],
            "cost_usd": result.cost_usd,
            "seconds": round(time.perf_counter() - started, 3),
        }

    def _slot(self) -> asyncio.Lock:
        if self._busy.locked():
            raise ConflictError(
                "The Studio is already waiting for a model answer.",
                "Wait for it to finish, then try again.",
                code="busy",
            )
        return self._busy


def _clip(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""
