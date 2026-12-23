"""The ``*.agent.yaml`` format: a named, reusable worker (SPEC "Agents")."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from texoflow.spec.common import Identifier, Limits, Permissions, SpecModel, Version
from texoflow.spec.fields import TEXT_OUTPUT, FieldSpec, object_of

THREAD_COLOURS = (
    "indigo", "teal", "plum", "slate", "madder", "weld", "saffron", "moss",
)  # fmt: skip
ThreadColour = Literal["indigo", "teal", "plum", "slate", "madder", "weld", "saffron", "moss"]
AgentIcon = Literal[
    "search", "compass", "pen", "note", "book", "chat", "headset", "people", "receipt", "coins",
    "wrench", "code", "chart", "scales", "shield", "checklist", "mail", "calendar", "globe",
    "megaphone", "box", "bulb", "flask", "image", "spool",
]  # fmt: skip


class AgentBody(SpecModel):
    """Everything an agent needs except its id (used inline in a flow, too)."""

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)
    task: str = Field(min_length=1, max_length=2_000)
    instructions: str | None = None
    model: str = Field(min_length=1)
    tools: list[Identifier] = Field(default_factory=list)
    delegates: list[Identifier] = Field(default_factory=list)
    input_schema: dict[str, FieldSpec] | None = None
    output_schema: dict[str, FieldSpec] | None = None
    limits: Limits = Field(default_factory=lambda: Limits(max_steps=8))
    permissions: Permissions = Field(default_factory=Permissions)
    color: ThreadColour = "indigo"
    icon: AgentIcon | None = None
    """How the Studio draws the agent; without one it picks an icon that fits the name."""

    def output_type(self) -> FieldSpec:
        """The type of this agent's result."""
        if self.output_schema is None:
            return TEXT_OUTPUT
        return object_of(self.output_schema)


class AgentSpec(AgentBody):
    """An agent file. ``id`` must match the file name: ``agents/<id>.agent.yaml``."""

    version: Version
    id: Identifier
