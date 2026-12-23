"""A11Y-4: at 200% zoom (half the window, in CSS pixels) nothing is cut off or out of reach."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, step

FLOW = "/?flow=weekly_brief"

# Controls that stick out of the window sideways, or are squeezed below their own text.
CUT_OFF = """() => [...document.querySelectorAll('button, select, input, a')]
  .filter((el) => el.checkVisibility() && !el.closest('.react-flow'))
  .filter((el) => {
    const box = el.getBoundingClientRect();
    return box.left < -1 || box.right > window.innerWidth + 1
      || (el.tagName === 'BUTTON' && el.scrollWidth > el.clientWidth + 1);
  })
  .map((el) => el.getAttribute('aria-label') || el.textContent)"""


@pytest.fixture
def zoomed(open_studio: Open, studio_root: Path) -> Page:
    page = open_studio(studio_root, path=FLOW, width=1440)
    page.set_viewport_size({"width": 720, "height": 450})
    return page


def test_every_control_stays_in_the_window(zoomed: Page) -> None:
    page = zoomed
    assert page.evaluate(CUT_OFF) == []
    page.get_by_role("button", name="Show library").click()
    assert page.evaluate(CUT_OFF) == []
    page.get_by_role("button", name="Hide library").click()
    step(page, "Plan").focus()
    page.keyboard.press("Enter")
    assert page.evaluate(CUT_OFF) == []
    page.get_by_role("button", name="Hide inspector").click()
    page.get_by_role("radio", name="Outline").check(force=True)
    page.get_by_role("button", name="Plan Model call").click()
    assert page.evaluate(CUT_OFF) == []
    page.get_by_role("button", name="Show run details").click()
    expect(page.get_by_label("Topic")).to_be_visible()
    assert page.evaluate(CUT_OFF) == []


def test_larger_text_alone_keeps_every_control(open_studio: Open, studio_root: Path) -> None:
    """Browsers can also enlarge only the text: sizes are in rem, so they follow."""
    page = open_studio(studio_root, path=FLOW)
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    size = page.get_by_role("button", name="Run").first.evaluate(
        "n => getComputedStyle(n).fontSize"
    )
    assert size == "28px"
    assert page.evaluate(CUT_OFF) == []


def test_the_zoom_button_says_the_scale_and_sets_it_to_full_size(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    zoom = page.get_by_role("group", name="Zoom")
    zoom.get_by_role("button", name="Zoom out").click()
    scale = zoom.get_by_role("button", name="Set it to 100%")
    expect(scale).not_to_have_text("100%")
    scale.click()
    expect(scale).to_have_text("100%")
    assert step(page, "Plan").bounding_box()["height"] == pytest.approx(56, abs=1)


def test_a_new_workflow_shows_where_its_next_step_goes(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    page.get_by_role("banner").get_by_role("button", name="New workflow").click()
    page.get_by_label("Workflow name").fill("Fact check")
    page.get_by_role("button", name="Create workflow").click()
    invitation = page.get_by_role("button", name="Add a step Pick one")
    for press in ("Zoom in", "Zoom out", "Zoom out"):
        first = step(page, "Start").bounding_box()
        card = invitation.bounding_box()
        assert card["x"] == pytest.approx(first["x"] + first["width"] + 48, abs=1)
        middle = first["y"] + first["height"] / 2
        assert card["y"] + card["height"] / 2 == pytest.approx(middle, abs=1)
        page.get_by_role("button", name=press).click()
        page.wait_for_timeout(300)
    # It leads to the steps to choose from; with one added it has done its work.
    invitation.click()
    expect(page.get_by_role("tab", name="Steps")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Enter")
    expect(invitation).to_have_count(0)
