"""JSON Schema for the file formats: for the Studio's forms, and for editors (``texo schema``)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from texoflow.spec.agent import AgentSpec
from texoflow.spec.flow import FlowSpec
from texoflow.spec.layout import Layout
from texoflow.spec.tests import FlowTests

SchemaKind = Literal["flow", "agent", "test", "project", "layout"]
_MODELS: dict[str, type[BaseModel]] = {
    "flow": FlowSpec,
    "agent": AgentSpec,
    "test": FlowTests,
    "layout": Layout,
}


def json_schema(kind: SchemaKind) -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) for one file format."""
    schema = _model(kind).model_json_schema(by_alias=True, mode="validation")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        # texo.toml has no version number of its own.
        "title": "Texo Flow project file (texo.toml)"
        if kind == "project"
        else f"Texo Flow {kind} file, version 1",
        **{k: v for k, v in schema.items() if k != "title"},
    }


def _model(kind: SchemaKind) -> type[BaseModel]:
    if kind == "project":
        from texoflow.project import ProjectConfig  # noqa: PLC0415 - it is built on this package

        return ProjectConfig
    return _MODELS[kind]
