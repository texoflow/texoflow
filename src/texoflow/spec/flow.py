"""The ``*.flow.yaml`` format (SPEC "Technical specification")."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from texoflow.spec.common import MAX_EDGES, MAX_NODES, Identifier, Limits, Permissions, SpecModel
from texoflow.spec.fields import FieldSpec, OutputSpec
from texoflow.spec.nodes import Edge, Node

MIN_RISK_REASON = 20


class FlowSpec(SpecModel):
    """A workflow: typed inputs and outputs, nodes, and the edges between them."""

    version: Literal[1]
    name: Identifier
    description: str | None = None
    inputs: dict[Identifier, FieldSpec] = Field(default_factory=dict)
    outputs: dict[Identifier, OutputSpec] = Field(default_factory=dict)
    nodes: dict[Identifier, Node] = Field(min_length=1, max_length=MAX_NODES)
    edges: list[Edge] = Field(default_factory=list, max_length=MAX_EDGES)
    limits: Limits = Field(default_factory=Limits)
    permissions: Permissions = Field(default_factory=Permissions)
    accept_risk: dict[Literal["trifecta"], str] | None = None

    @field_validator("accept_risk")
    @classmethod
    def _reason_written(
        cls, value: dict[Literal["trifecta"], str] | None
    ) -> dict[Literal["trifecta"], str] | None:
        for rule, reason in (value or {}).items():
            if len(reason.strip()) < MIN_RISK_REASON:
                raise ValueError(
                    f"accept_risk.{rule} needs a written reason of at least "
                    f"{MIN_RISK_REASON} characters explaining why the risk is acceptable"
                )
        return value
