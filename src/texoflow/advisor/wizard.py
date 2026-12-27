"""The offline wizard: three questions, then an agent pattern and a template that shows it.

``texo init --wizard`` and the Studio's "Help me choose" both ask ``QUESTIONS`` and show what
``recommend`` returns, so they always give the same advice.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from texoflow.errors import TexoError


@dataclass(frozen=True)
class Option:
    """One answer to choose."""

    value: str
    label: str


@dataclass(frozen=True)
class Question:
    """One question of the wizard, with its answers."""

    id: str
    text: str
    options: tuple[Option, ...]


@dataclass(frozen=True)
class Advice:
    """A pattern, the bundled template that shows it, why it fits, and what to do next.

    Commands and names from files are between backticks in ``next``.
    """

    pattern: str
    template: str
    why: tuple[str, ...]
    next: tuple[str, ...]


@dataclass(frozen=True)
class _Pattern:
    """What to recommend for one goal."""

    label: str
    """The goal, as an answer to the first question."""
    pattern: str
    template: str
    why: str


_GOALS: dict[str, _Pattern] = {
    "sort": _Pattern(
        "Sort requests and send each to the right agent",
        "Router",
        "support_triage",
        "A router picks one agent for each request, by fixed rules first and by reading the "
        "agents' descriptions when no rule fits.",
    ),
    "write": _Pattern(
        "Research something, then write about it",
        "Pipeline",
        "research_write",
        "A pipeline gives each stage its own agent, so you can change or test one stage "
        "without touching the others.",
    ),
    "improve": _Pattern(
        "Keep improving a text until it is good enough",
        "Review loop",
        "review_loop",
        "One agent writes and another checks, for a set number of rounds at most, so the cost "
        "has a ceiling.",
    ),
    "angles": _Pattern(
        "Look at one thing from several angles",
        "Parallel specialists",
        "contract_review",
        "Specialists work at the same time, each with one narrow job, and a last agent "
        "combines what they found.",
    ),
    "answer": _Pattern(
        "Answer questions from my files",
        "Single agent with a tool",
        "folder_qa",
        "One agent is enough: a fixed step reads the folder you allow, and the agent answers "
        "from those files and names them.",
    ),
    "simple": _Pattern(
        "Do one small task",
        "Single model call",
        "hello",
        "One model call is the cheapest and most predictable workflow. Add agents only when "
        "it falls short.",
    ),
}

QUESTIONS: tuple[Question, ...] = (
    Question(
        "goal",
        "What should it do?",
        tuple(Option(value, goal.label) for value, goal in _GOALS.items()),
    ),
    Question(
        "data",
        "How sensitive is the data?",
        (
            Option("public", "Public, or nothing sensitive"),
            Option("internal", "Internal to my team"),
            Option("private", "Personal or confidential"),
        ),
    ),
    Question(
        "budget",
        "What may it cost?",
        (
            Option("free", "Nothing: run models on this computer"),
            Option("low", "A few cents a run"),
            Option("quality", "More, for the best answers"),
        ),
    ),
)

_BUDGET_STEPS = {
    "free": "Install Ollama and run `ollama pull llama3.2` once. The models named `fast` and "
    "`smart` in `texo.toml` already use it.",
    "low": "In `texo.toml`, point `fast` and `smart` at a small hosted model. The workflow's cost "
    "limit is checked before every model call.",
    "quality": "In `texo.toml`, point `smart` at the strongest model you have a key for, and keep "
    "a small one for `fast`. The workflow's cost limit is checked before every model call.",
}


def recommend(answers: Mapping[str, str]) -> Advice:
    """Advice for one answer to each of ``QUESTIONS``."""
    for question in QUESTIONS:
        known = [option.value for option in question.options]
        if answers.get(question.id) not in known:
            raise TexoError(
                f"The question '{question.text}' has no valid answer.",
                f"Answer '{question.id}' with one of: {', '.join(known)}.",
                code="wizard_answer",
            )
    goal = _GOALS[answers["goal"]]
    data, budget = answers["data"], answers["budget"]
    why = [goal.why]
    steps = [_BUDGET_STEPS[budget]]
    if data == "private":
        steps.append(
            "Label the inputs that hold confidential data with `sensitivity: private`. Then "
            "`texo lint` refuses a workflow that could leak them."
        )
        if budget == "free":
            why.append("With models on this computer, no model provider sees the data.")
        else:
            steps.append(
                "A hosted model sends the data to its provider. Read how long the provider "
                "keeps it first, or use a local model for the steps that read it."
            )
    if data != "public" and goal.template != "support_triage":
        steps.append("Add an approval step before a result goes to anybody outside.")
    return Advice(goal.pattern, goal.template, tuple(why), tuple(steps))
