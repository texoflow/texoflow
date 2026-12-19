"""Helpers for runtime tests: write a small flow into a copy of the fixture project."""

from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from texoflow import Workflow, load
from texoflow.providers import FakeProvider

FlowFactory = Callable[..., Workflow]


@pytest.fixture
def make_flow(project_copy: Path) -> FlowFactory:
    """``make_flow(yaml_text, provider=..., **load_options)`` -> a loaded Workflow."""

    def build(text: str, name: str = "t", **options: Any) -> Workflow:
        path = project_copy / "workflows" / f"{name}.flow.yaml"
        body = textwrap.dedent(text).strip() + "\n"
        if not body.startswith("version:"):
            body = f"version: 1\nname: {name}\n" + body
        if "\npermissions:" not in body:
            # The fixture's models use the 'openai' provider, whose key is the 'openai' secret.
            body += "permissions:\n  secrets: [openai]\n"
        path.write_text(body, encoding="utf-8")
        options.setdefault("provider", FakeProvider())
        return load(path, **options)

    return build
