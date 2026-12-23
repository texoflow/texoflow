"""The ``*.flow.yaml`` format (SPEC "Technical specification")."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from texoflow.spec.common import (
    MAX_EDGES,
    MAX_NODES,
    Identifier,
    Limits,
    Permissions,
    SpecModel,
    Version,
)
from texoflow.spec.fields import FieldSpec, OutputSpec
from texoflow.spec.nodes import Edge, Node

MIN_RISK_REASON = 20


def is_labelled(spec: FieldSpec) -> bool:
    """Whether a field, or anything inside it, has a ``trust`` or ``sensitivity`` label."""
    inside = [*(spec.properties or {}).values(), *([spec.items] if spec.items else [])]
    return bool(spec.trust or spec.sensitivity) or any(map(is_labelled, inside))


class FlowSpec(SpecModel):
    """A workflow: typed inputs and outputs, nodes, and the edges between them."""

    version: Version
    name: Identifier
    description: str | None = None
    inputs: dict[Identifier, FieldSpec] = Field(default_factory=dict)
    outputs: dict[Identifier, OutputSpec] = Field(default_factory=dict)
    nodes: dict[Identifier, Node] = Field(min_length=1, max_length=MAX_NODES)
    edges: list[Edge] = Field(default_factory=list, max_length=MAX_EDGES)
    limits: Limits = Field(default_factory=Limits)
    permissions: Permissions = Field(default_factory=Permissions)
    accept_risk: dict[Literal["trifecta"], str] | None = None

    @field_validator("outputs")
    @classmethod
    def _no_output_labels(cls, value: dict[str, OutputSpec]) -> dict[str, OutputSpec]:
        for name, spec in value.items():
            if is_labelled(spec):
                raise ValueError(
                    f"outputs.{name} has a trust or sensitivity label, which means nothing on a "
                    "flow's output; put it where the content comes in: on the flow's input, or on "
                    "the output_schema of the agent or step that produces it"
                )
        return value

    @field_validator("accept_risk")
    @classmethod
    def _reason_written(
        cls, value: dict[Literal["trifecta"], str] | None
    ) -> dict[Literal["trifecta"], str] | None:
        for rule, reason in (value or {}).items():
            if len(reason.strip()) < MIN_RISK_REASON:
                raise ValueError(
                    f"accept_risk.{rule} needs a written reason of at least "
                    f"{MIN_RISK_REASON} characters; explain why the risk is acceptable"
                )
        return value
