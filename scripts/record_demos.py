"""Re-record the bundled templates' demo responses (run after changing a template).

    uv run python scripts/record_demos.py

Each template gets ``workflows/<flow>.recording.json``: the answers ``texo run --demo`` and
``texo test`` replay. The answers are written here by hand (no model is called), so the demo
is the same on every machine and needs no API key.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from texoflow import load
from texoflow.cli.scaffold import init_project, templates
from texoflow.providers import ChatRequest, FakeProvider
from texoflow.providers.fake import Recorder

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "texoflow" / "templates"

ANSWERS: dict[str, Any] = {
    "summary": (
        "Texo Flow runs AI-agent workflows as reviewable YAML files inside your project and "
        "checks every call against the permissions each flow declares."
    ),
    "category": {"category": "billing", "urgent": False},
    "reply": {
        "reply": (
            "Hi Priya, thank you for letting us know, and sorry about the double charge on "
            "INV-2041. I have asked our billing team to refund the second payment; you will "
            "see it back on your card within 5 to 7 working days."
        )
    },
}


def answer(request: ChatRequest) -> Any:
    schema = request.output_schema or {}
    fields = set(schema.get("properties", {}))
    if "category" in fields:
        return json.dumps(ANSWERS["category"])
    if "reply" in fields:
        return json.dumps(ANSWERS["reply"])
    return ANSWERS["summary"]


def main() -> int:
    for name, info in templates().items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            init_project(root, name)
            target = TEMPLATES / name / "workflows" / f"{info.flow}.recording.json"
            target.unlink(missing_ok=True)
            flow = load(
                root / "workflows" / f"{info.flow}.flow.yaml",
                provider=Recorder(FakeProvider(answer), target),
                checkpoints=False,
            )
            result = flow.run(info.demo_inputs, approve=lambda request: True)
            result.raise_for_status()
            print(f"{name}: {result.status}, outputs {json.dumps(result.outputs)[:100]}")  # noqa: T201 - a maintainer script
    return 0


if __name__ == "__main__":
    sys.exit(main())
