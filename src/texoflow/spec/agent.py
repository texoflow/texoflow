"""The ``*.agent.yaml`` format: a named, reusable worker."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    field_validator,
    model_serializer,
)

from texoflow.spec.common import (
    SKILL_TOOL,
    Identifier,
    Limits,
    Permissions,
    SkillName,
    SpecModel,
    Version,
)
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
    skills: list[SkillName] = Field(default_factory=list, max_length=20)
    """Folders of instructions in ``.agents/skills/`` that the model can load."""
    input_schema: dict[str, FieldSpec] | None = None
    output_schema: dict[str, FieldSpec] | None = None
    limits: Limits = Field(default_factory=lambda: Limits(max_steps=8))
    permissions: Permissions = Field(default_factory=Permissions)
    color: ThreadColour = "indigo"
    icon: AgentIcon | None = None
    """How the Studio draws the agent; without one it picks an icon that fits the name."""

    # Not a check of the whole model: that would change how pydantic names an agent in its errors.
    @field_validator("skills")
    @classmethod
    def _one_load_skill(cls, skills: list[str], info: ValidationInfo) -> list[str]:
        if skills and SKILL_TOOL in info.data.get("tools", ()):
            raise ValueError(
                f"an agent with skills gets a tool named {SKILL_TOOL}; give your own tool of that "
                "name another one"
            )
        return skills

    @model_serializer(mode="wrap")
    def _leave_out_what_is_new(self, usual: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Without ``skills`` while there are none: they came with 0.3.0, and a run that an
        older version paused goes on only if its workflow still reads the same."""
        data: dict[str, Any] = usual(self)
        if not data.get("skills"):
            data.pop("skills", None)
        return data

    def output_type(self) -> FieldSpec:
        """The type of this agent's result."""
        if self.output_schema is None:
            return TEXT_OUTPUT
        return object_of(self.output_schema)


class AgentSpec(AgentBody):
    """An agent file. ``id`` must match the file name: ``agents/<id>.agent.yaml``."""

    version: Version
    id: Identifier
