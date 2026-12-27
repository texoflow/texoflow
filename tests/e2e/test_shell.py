"""How the Studio behaves: panels, keyboard, themes, live files, runs and a stopped server."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, PacedProvider
from tests.e2e.conftest import step as canvas_step
from tests.e2e.test_screens import ANSWERS, start_run
from texoflow.cli.scaffold import init_project, templates

FLOW = "/?flow=weekly_brief"


def background(page: Page) -> str:
    return str(page.evaluate("getComputedStyle(document.body).backgroundColor"))


def test_panels_hide_and_return_with_the_keyboard(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    page.get_by_role("button", name="Show inspector").click()
    for panel in ("library", "inspector"):
        page.get_by_role("button", name=f"Hide {panel}").press("Enter")
        expect(page.get_by_role("complementary", name=panel.capitalize())).to_have_count(0)
        expect(page.get_by_role("button", name=f"Show {panel}")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_role("complementary", name=panel.capitalize())).to_be_visible()
        expect(page.get_by_role("button", name=f"Hide {panel}")).to_be_focused()


def test_a_small_window_gives_the_canvas_the_room(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW, width=1024)
    expect(canvas_step(page, "Approve")).to_be_in_viewport(ratio=0.99)
    expect(page.get_by_role("complementary")).to_have_count(0)
    canvas_step(page, "Plan").click()
    expect(page.get_by_role("complementary", name="Inspector")).to_contain_text("Model call")


def test_tabs_and_views_follow_the_arrow_keys(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    page.get_by_role("tab", name="Agents").press("ArrowRight")
    expect(page.get_by_role("tab", name="Steps")).to_be_focused()
    expect(page.get_by_role("tabpanel", name="Steps")).to_contain_text("Model call")
    page.get_by_role("radio", name="Canvas").press("ArrowRight")
    outline = page.get_by_role("region", name="Outline")
    expect(outline.get_by_role("listitem")).to_have_count(6)
    # The outline shows a step's settings in the list, right after its name.
    outline.get_by_role("button", name="Brief writer Agent").press("Enter")
    expect(outline.get_by_role("group", name="Brief writer settings")).to_be_visible()


def test_a_step_opens_from_the_keyboard(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    canvas_step(page, "Combine").press("Enter")
    expect(page.get_by_role("complementary", name="Inspector")).to_contain_text("Combine")


def test_choosing_a_step_keeps_it_in_sight(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step = canvas_step(page, "Approve")
    before = step.bounding_box()
    step.click()
    expect(page.get_by_role("complementary", name="Inspector")).to_be_visible()
    expect(step).to_be_in_viewport(ratio=0.99)
    after = step.bounding_box()
    assert before
    assert after
    assert after["width"] == pytest.approx(before["width"], abs=1)  # nothing was scaled


def test_opening_details_never_shrinks_the_canvas(open_studio: Open, studio_root: Path) -> None:
    file = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("model: smart", "model: smrt", 1), encoding="utf-8")
    page = open_studio(studio_root, path=FLOW)
    step = canvas_step(page, "Market researcher")
    before = step.bounding_box()
    page.get_by_label("Library").get_by_role("button", name=re.compile("^Brief writer")).click()
    expect(page.get_by_role("complementary", name="Inspector")).to_be_visible()
    page.get_by_role("button", name="1 error").click()
    after = step.bounding_box()
    assert before
    assert after
    assert after["width"] == pytest.approx(before["width"], abs=1)


def test_theme_follows_the_system_and_remembers_a_choice(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW, scheme="dark")
    loaded = page.get_by_role("button", name="Checks passed")  # the bar moves until it is there
    expect(loaded).to_be_visible()
    expect(page.get_by_role("radio", name="Same as system")).to_be_checked()
    dark = background(page)
    page.emulate_media(color_scheme="light")
    light = background(page)
    assert dark != light
    page.get_by_role("radio", name="Dark theme").check(force=True)
    assert background(page) == dark
    page.reload()
    expect(loaded).to_be_visible()
    expect(page.get_by_role("radio", name="Dark theme")).to_be_checked()
    assert background(page) == dark
    page.get_by_role("radio", name="Same as system").check(force=True)
    assert background(page) == light


def test_a_change_on_disk_shows_without_reloading(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    agent = studio_root / "agents" / "brief_writer.agent.yaml"
    text = agent.read_text(encoding="utf-8")
    agent.write_text(text.replace("name: Brief writer", "name: Head writer"), encoding="utf-8")
    expect(canvas_step(page, "Head writer")).to_be_visible()


def test_a_template_starts_an_empty_project(open_studio: Open, tmp_path: Path) -> None:
    root = tmp_path / "corner-shop"
    init_project(root, None)
    page = open_studio(root)
    page.get_by_role("main").get_by_role("button", name="Add Support triage").click()
    expect(page.get_by_label("Workflow", exact=True)).to_have_value("support_triage")
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    assert (root / "workflows" / "support_triage.flow.yaml").is_file()


def test_a_missing_input_is_explained_and_focused(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS)
    page = open_studio(studio_root, provider, path=FLOW)
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    topic = page.get_by_label("Topic")
    expect(topic).to_be_focused()
    page.get_by_role("region", name="Inputs").get_by_role("button", name="Run").click()
    expect(topic).to_be_focused()
    expect(topic).to_have_accessible_description(
        "What the brief is about. Fill this in to run the workflow."
    )
    assert provider.calls == []


@pytest.mark.parametrize(
    ("answer", "outcome"), [("Approve", "Run finished"), ("Reject", "Run rejected")]
)
def test_a_person_decides(open_studio: Open, studio_root: Path, answer: str, outcome: str) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS), path=FLOW)
    start_run(page)
    page.get_by_role("group", name="Approval: Approve").get_by_role(
        "button", name=answer, exact=True
    ).click()
    expect(page.get_by_text(outcome, exact=True)).to_be_visible()
    decided = {"Approve": "approved", "Reject": "rejected"}[answer]
    expect(canvas_step(page, f"Approve, Approval, {decided}")).to_be_visible()
    shown = page.get_by_role("region", name="Result").get_by_text("Stock the small repair kit")
    expect(shown).to_have_count(1 if answer == "Approve" else 0)


def test_an_answer_goes_to_the_run_on_screen(open_studio: Open, studio_root: Path) -> None:
    """A newer run that cannot be loaded must not leave the older run's Approve button behind."""
    page = open_studio(studio_root, PacedProvider(ANSWERS * 2), path=FLOW)
    start_run(page)
    approve = page.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_be_enabled()
    open_studio.requests_may_fail = True
    page.route("**/api/runs/*", lambda route: route.abort())
    page.get_by_role("region", name="Inputs").get_by_role("button", name="Run").click()
    expect(page.get_by_role("region", name="Result").get_by_role("alert")).to_be_visible()
    expect(approve).to_have_count(0)


def test_hidden_characters_show_before_approval(open_studio: Open, studio_root: Path) -> None:
    """Text direction marks could make the value read differently from what is sent."""
    answers = [*ANSWERS[:3], "Pay \u202e001\u202c euros\u200b"]
    page = open_studio(studio_root, PacedProvider(answers), path=FLOW)
    start_run(page)
    asked = page.get_by_role("group", name="Approval: Approve")
    expect(asked).to_contain_text("Pay [U+202E]001[U+202C] euros[U+200B]")


def test_a_waiting_run_is_found_after_a_reload(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS), path=FLOW)
    start_run(page)
    expect(page.get_by_text("Waiting for approval", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("Waiting for approval", exact=True)).to_be_visible()


def test_a_run_can_be_stopped(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3
    page = open_studio(studio_root, provider, path=FLOW)
    start_run(page)
    expect(canvas_step(page, "Brief writer, Agent, running")).to_be_visible()
    # Stop is where Run was, so it is in reach with the run panel closed too.
    page.get_by_role("button", name="Hide run details").click()
    page.get_by_role("banner").get_by_role("button", name="Stop").press("Enter")
    expect(page.get_by_text("Run failed", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Stop")).to_have_count(0)
    # It is the same button, so the keyboard is still on it.
    expect(page.get_by_role("banner").get_by_role("button", name="Run")).to_be_focused()
    # The step after the stopped one is not still waiting: the run is over.
    expect(canvas_step(page, "Approve, Approval, not run")).to_be_visible()


# Every step of a picture lies inside its frame.
OUTSIDE = """(pictures) => pictures.filter((svg) => {
  const frame = svg.getBoundingClientRect();
  const steps = [...svg.querySelectorAll('.sketch-tile > rect')];
  return steps.length === 0 || steps.some((step) => {
    const box = step.getBoundingClientRect();
    return box.left < frame.left + 3 || box.right > frame.right - 3
      || box.top < frame.top + 3 || box.bottom > frame.bottom - 3;
  });
}).length"""


def test_the_first_page_draws_every_template(open_studio: Open, tmp_path: Path) -> None:
    root = tmp_path / "corner-shop"
    init_project(root, None)
    page = open_studio(root)
    listed = page.get_by_role("region", name="Templates").get_by_role("listitem")
    expect(listed).to_have_count(len(templates()))
    drawn = listed.locator("svg.sketch")
    expect(drawn).to_have_count(len(templates()))
    assert drawn.evaluate_all(OUTSIDE) == 0


def test_a_stopped_studio_says_how_to_return(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    open_studio.stop_server()
    expect(page.get_by_role("alert")).to_contain_text("Run texo studio in your terminal again")
