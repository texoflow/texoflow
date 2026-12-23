"""A11Y-3: run progress and errors are announced without moving the focus."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, start_run

FLOW = "/?flow=weekly_brief"
RECORD = """() => {
  window.heard = [];
  new MutationObserver(() => {
    for (const region of document.querySelectorAll('[role=status]')) {
      const text = region.textContent.trim();
      if (text && window.heard.at(-1) !== text) window.heard.push(text);
    }
  }).observe(document.body, { childList: true, characterData: true, subtree: true });
}"""


def heard(page: Page) -> list[str]:
    return list(page.evaluate("window.heard"))


def test_a_run_is_announced_from_start_to_finish(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3  # the plan and both researchers are done, so the merge is too
    page = open_studio(studio_root, provider, path=FLOW)
    page.evaluate(RECORD)
    start_run(page)
    progress = page.get_by_role("status").filter(has_text="Step 4 of 6 finished.")
    expect(progress).to_have_count(1)
    provider.hold_at = None
    expect(
        page.get_by_role("status").filter(has_text="Waiting for approval: Approve.")
    ).to_have_count(1)
    page.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="Run finished.")).to_have_count(1)
    said = heard(page)
    order = ["Step 4 of 6 finished.", "Waiting for approval: Approve.", "Run finished."]
    assert [line for line in said if line in order] == order, said


def test_a_failure_says_which_step_and_why(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS[:3]), path=FLOW)
    start_run(page)
    expect(page.get_by_text("Run failed", exact=True)).to_be_visible()
    said = page.get_by_role("status").filter(has_text="Brief writer failed: ")
    expect(said).to_have_count(1)
    assert "error:" not in said.inner_text()
    assert "Fix:" not in said.inner_text()


def test_errors_that_appear_while_editing_are_announced(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Plan").click()
    page.keyboard.press("Delete")
    expect(page.get_by_role("status").filter(has_text="errors. ")).to_have_count(1)
