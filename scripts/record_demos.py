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

FIRST_DRAFT = (
    "Exports to CSV now include comments. Download one from any board to see who said what."
)
SECOND_DRAFT = (
    "Your CSV exports now include every comment, with its author and date. Export any board as "
    "before and the comments appear in their own column."
)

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
    "notes": {
        "notes": [
            "A workflow in version control gets the same review as code: every prompt change "
            "is a diff someone approves.",
            "Plain files let a team see who changed an agent, when, and why.",
            "Rolling back a bad prompt is a revert, not a hunt through a web console.",
            "Tests that replay recorded answers catch changes in behaviour before they ship.",
            "Opinion: small teams gain most, since they cannot afford a separate platform team.",
        ]
    },
    "draft": {
        "draft": (
            "Small teams should keep their AI workflows in version control, beside the code "
            "they serve. Every prompt change then becomes a diff that someone reviews, and the "
            "history shows who changed an agent, when and why. A bad prompt is undone with a "
            "revert. Recorded answers let tests replay a workflow and catch a change in "
            "behaviour before it ships. For a team without a platform group, that is the "
            "cheapest safety net there is."
        )
    },
    "article": {
        "article": (
            "Keep your AI workflows in version control, next to the code they serve. Each "
            "prompt change becomes a reviewed diff; the history shows who changed an agent and "
            "why; a bad prompt is one revert away. Tests that replay recorded answers catch "
            "changed behaviour before release. For a small team with no platform group, it is "
            "the cheapest safety net available."
        )
    },
    "legal": {
        "findings": [
            "Clause 1: the contract renews for 12 months unless notice is given 90 days ahead. "
            "Ask for 30 days' notice and no automatic renewal.",
            "Clause 3: the client's liability is unlimited while the supplier's is capped. Ask "
            "for the same cap on both sides.",
            "Clause 5: the client can only leave for material breach. Ask for termination for "
            "convenience with 60 days' notice.",
        ]
    },
    "money": {
        "findings": [
            "Clause 2: 2% interest a month on late payments is about 27% a year. Ask for the "
            "statutory rate.",
        ]
    },
    "data": {
        "findings": [
            "Clause 4: client data may be stored in any country, which can break GDPR transfer "
            "rules. Ask for storage in the EU or approved countries only.",
        ]
    },
    "contract": {
        "summary": (
            "The most serious problem is unlimited liability for the client in clause 3 while "
            "the supplier's is capped. Clause 4 lets client data leave the EU, a GDPR risk. "
            "The client is locked in: automatic 12-month renewals with 90 days' notice and no "
            "exit except for material breach. Late-payment interest of 2% a month is high. "
            "Do not sign until clauses 3 and 4 are changed."
        ),
        "risk": "high",
    },
    "folder": {
        "answer": (
            "Refunds go back to the paying card within 5 to 7 working days of approval. Anyone "
            "in the billing team can approve up to EUR 500; larger refunds need the head of "
            "finance."
        ),
        "sources": ["example_notes/refunds.md"],
    },
}

# Each reviewer is told what to look for in its task.
REVIEWERS = {
    "liability, termination": "legal",
    "payment deadlines": "money",
    "data storage": "data",
}


def answer(request: ChatRequest) -> Any:
    schema = request.output_schema or {}
    fields = frozenset(schema.get("properties", {}))
    text = " ".join(str(m.content) for m in request.messages)
    if not fields:
        return ANSWERS["summary"]
    return json.dumps(_structured(fields, text))


# Answers chosen by the output fields alone.
BY_FIELDS: dict[frozenset[str], str] = {
    frozenset({"category", "urgent"}): "category",
    frozenset({"reply"}): "reply",
    frozenset({"notes"}): "notes",
    frozenset({"article"}): "article",
    frozenset({"summary", "risk"}): "contract",
    frozenset({"answer", "sources"}): "folder",
}


def _structured(fields: frozenset[str], text: str) -> Any:
    if fields in BY_FIELDS:
        return ANSWERS[BY_FIELDS[fields]]
    if fields == {"draft"}:
        # The article writer gets notes; the review loop's writer gets a brief and feedback.
        if "notes" in text and "brief" not in text:
            return ANSWERS["draft"]
        return {"draft": SECOND_DRAFT if "author and date" in text else FIRST_DRAFT}
    if fields == {"approved", "feedback"}:
        if SECOND_DRAFT in text:
            return {"approved": True, "feedback": ""}
        return {
            "approved": False,
            "feedback": "Say what a comment export contains (author and date) and where the "
            "comments appear in the file.",
        }
    if fields == {"findings"}:
        return ANSWERS[next(key for task, key in REVIEWERS.items() if task in text)]
    raise ValueError(f"No recorded answer for fields {sorted(fields)}")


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
