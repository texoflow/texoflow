"""T-2: the offline wizard recommends a pattern and a template that exists, from rules alone."""

from __future__ import annotations

import itertools

import pytest

from texoflow.advisor import QUESTIONS, recommend
from texoflow.cli.scaffold import templates
from texoflow.errors import TexoError

GOAL, DATA, BUDGET = QUESTIONS


@pytest.mark.parametrize("goal", [o.value for o in GOAL.options])
def test_every_combination_gives_a_bundled_template(goal: str) -> None:
    known = templates()
    for data, budget in itertools.product(DATA.options, BUDGET.options):
        advice = recommend({"goal": goal, "data": data.value, "budget": budget.value})
        assert advice.template in known
        assert advice.pattern
        assert advice.why
        assert advice.next


def test_every_template_can_be_recommended() -> None:
    found = {
        recommend({"goal": o.value, "data": "public", "budget": "free"}).template
        for o in GOAL.options
    }
    assert found == set(templates())


def test_confidential_data_changes_the_advice() -> None:
    local = recommend({"goal": "answer", "data": "private", "budget": "free"})
    assert any("no model provider sees" in line for line in local.why)
    assert any("sensitivity: private" in line for line in local.next)
    assert not any("hosted model sends" in line for line in local.next)
    hosted = recommend({"goal": "answer", "data": "private", "budget": "quality"})
    assert any("hosted model sends the data to its provider" in line for line in hosted.next)


@pytest.mark.parametrize("answers", [{}, {"goal": "sort", "data": "public", "budget": "infinite"}])
def test_a_missing_or_unknown_answer_says_what_to_choose(answers: dict[str, str]) -> None:
    with pytest.raises(TexoError) as exc:
        recommend(answers)
    assert "with one of" in str(exc.value)
