"""JSON Schema for the file formats: drives the editor's forms and the format reference."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from texoflow.spec.agent import AgentSpec
from texoflow.spec.flow import FlowSpec
from texoflow.spec.layout import Layout

SchemaKind = Literal["flow", "agent", "layout"]
_MODELS: dict[str, type[BaseModel]] = {"flow": FlowSpec, "agent": AgentSpec, "layout": Layout}


def json_schema(kind: SchemaKind) -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) for one file format."""
    model = _MODELS[kind]
    schema = model.model_json_schema(by_alias=True, mode="validation")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"Texo Flow {kind} file, version 1",
        **{k: v for k, v in schema.items() if k != "title"},
    }
