"""Node types for ``*.flow.yaml``.

Each node is one model, discriminated on ``type``. Value references (``$inputs.x``,
``$node.field``) are validated for shape here and resolved by the compiler.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from texoflow.spec.agent import AgentBody
from texoflow.spec.common import (
    MAX_EDGES,
    MAX_NODES,
    Identifier,
    InputValue,
    Limits,
    Retry,
    SecretName,
    SpecModel,
    looks_like_key,
)
from texoflow.spec.fields import FieldSpec

Edge = tuple[Identifier, Identifier]
"""``[source, target]``: ``target`` runs after ``source``."""


class NodeBase(SpecModel):
    """Fields every node may set."""

    description: str | None = None
    retry: Retry | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=86_400)


class AgentNode(NodeBase):
    """Run a library agent (by id) or a one-off inline agent."""

    type: Literal["agent"]
    agent: Identifier | AgentBody
    input: InputValue = None
    task: str | None = None
    tools: list[Identifier] | None = None
    limits: Limits | None = None
    fallback_model: str | None = None


class RouterRule(SpecModel):
    """The agent to use when a condition holds."""

    when: str
    agent: Identifier


class RouterNode(NodeBase):
    """Pick one agent: rules first, then a model reading the agents' descriptions."""

    type: Literal["router"]
    agents: list[Identifier] = Field(min_length=2)
    input: InputValue = None
    model: str | None = None
    rules: list[RouterRule] = Field(default_factory=list)
    default: Identifier | None = None


class ParallelNode(NodeBase):
    """Fan out: every step after this one starts at the same time."""

    type: Literal["parallel"]
    input: InputValue = None


class MergeNode(NodeBase):
    """Wait for every incoming edge and combine the results."""

    type: Literal["merge"]
    mode: Literal["object", "list"] = "object"


class LoopNode(NodeBase):
    """Repeat a few steps until ``until`` is true or ``max_rounds`` is reached."""

    type: Literal["loop"]
    input: InputValue = None
    max_rounds: int = Field(ge=1, le=50)
    until: str | None = None
    nodes: dict[Identifier, Node] = Field(min_length=1, max_length=MAX_NODES)
    edges: list[Edge] = Field(default_factory=list, max_length=MAX_EDGES)


class LlmNode(NodeBase):
    """One model call, optionally with a validated output schema."""

    type: Literal["llm"]
    model: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=100_000)
    system: str | None = None
    input: InputValue = None
    output_schema: dict[str, FieldSpec] | None = None
    temperature: float = Field(default=0.0, ge=0, le=2)
    fallback_model: str | None = None


class ToolNode(NodeBase):
    """Call a tool registered in ``texo.toml``."""

    type: Literal["tool"]
    tool: Identifier
    input: InputValue = None


class HttpAuth(SpecModel):
    """Attach a stored secret to the request without it ever appearing in the file."""

    secret: SecretName
    scheme: Literal["bearer", "header"] = "bearer"
    header: str = "Authorization"


class HttpNode(NodeBase):
    """Call a REST endpoint on an allowlisted host."""

    type: Literal["http"]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    url: str = Field(min_length=1)
    query: InputValue = None
    headers: dict[str, str] | None = None
    body: InputValue = None
    auth: HttpAuth | None = None
    response: Literal["json", "text"] = "json"
    max_bytes: int = Field(default=1_000_000, ge=1, le=50_000_000)

    @field_validator("headers")
    @classmethod
    def _no_credentials(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        """Keys belong in ``auth:``, which never shows them."""
        for name, header in (value or {}).items():
            lowered = name.lower()
            sensitive = lowered in _CREDENTIAL_HEADERS or any(
                word in lowered for word in ("key", "token", "secret", "password")
            )
            if sensitive or looks_like_key(header):
                raise ValueError(
                    f"header '{name}' looks like it holds a credential; never put keys in files. "
                    f"Use auth: {{secret: <name>, scheme: header, header: {name}}}"
                )
        return value


_CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})


class BranchCase(SpecModel):
    """The step to go to when a condition holds."""

    when: str
    goto: Identifier


class BranchNode(NodeBase):
    """Choose the next step from safe expressions; the other targets are skipped."""

    type: Literal["branch"]
    cases: list[BranchCase] = Field(min_length=1)
    default: Identifier | None = None


class MapNode(NodeBase):
    """Run one sub-step for every item of a list (``$item`` inside the sub-step)."""

    type: Literal["map"]
    over: str
    node: Node
    concurrency: int = Field(default=4, ge=1, le=32)
    max_items: int = Field(default=100, ge=1, le=10_000)


class TransformNode(NodeBase):
    """Fill a template (sandboxed Jinja2) or reshape data with ``set``."""

    type: Literal["transform"]
    input: InputValue = None
    template: str | None = Field(default=None, max_length=20_000)
    set: InputValue = None

    @model_validator(mode="after")
    def _one_of(self) -> TransformNode:
        if (self.template is None) == (self.set is None):
            raise ValueError(
                "a transform node needs exactly one of 'template' or 'set'; "
                "use template for text, set for named values"
            )
        return self


class HumanApprovalNode(NodeBase):
    """Pause until a person approves (CLI, Studio or callback). Never auto-approved."""

    type: Literal["human_approval"]
    input: InputValue = None
    message: str | None = None
    on_reject: Literal["stop", "continue"] = "stop"


class InputNode(NodeBase):
    """The workflow's typed inputs, as a step on the canvas (same values as ``$inputs``)."""

    type: Literal["input"]


class OutputNode(NodeBase):
    """Set the workflow's outputs."""

    type: Literal["output"]
    values: dict[Identifier, InputValue] = Field(min_length=1)


Node = Annotated[
    AgentNode
    | RouterNode
    | ParallelNode
    | MergeNode
    | LoopNode
    | LlmNode
    | ToolNode
    | HttpNode
    | BranchNode
    | MapNode
    | TransformNode
    | HumanApprovalNode
    | InputNode
    | OutputNode,
    Field(discriminator="type"),
]

LoopNode.model_rebuild()
MapNode.model_rebuild()

NODE_CLASSES: dict[str, type[NodeBase]] = {
    "agent": AgentNode, "router": RouterNode, "parallel": ParallelNode, "merge": MergeNode,
    "loop": LoopNode, "llm": LlmNode, "tool": ToolNode, "http": HttpNode,
    "branch": BranchNode, "map": MapNode, "transform": TransformNode,
    "human_approval": HumanApprovalNode, "input": InputNode, "output": OutputNode,
}  # fmt: skip
