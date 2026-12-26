"""Export in the browser: the file is shown in full, and written only as shown."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import SCREENS, Open, step
from tests.e2e.test_accessibility import check
from tests.e2e.test_screens import shoot
from tests.e2e.test_zoom import CUT_OFF

FLOW = "/?flow=weekly_brief"
FILE = "weekly_brief_openai.py"

# It has no permission for the address, and that is a reason not to write a file.
PRICE_CHECK = """version: 1
name: price_check
description: Read a price list and sum it up.
outputs:
  summary: {type: string, from: $sum_up.text}
nodes:
  fetch:
    type: http
    url: https://prices.example.com/list
  sum_up:
    type: llm
    model: smart
    prompt: Sum up this price list.
    input: {prices: $fetch.body}
edges:
  - [fetch, sum_up]
"""


@pytest.fixture(params=["light", "dark"])
def scheme(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def open_export(page: Page) -> Locator:
    page.get_by_role("banner").get_by_role("button", name="Export as Python").click()
    dialog = page.get_by_role("dialog", name="Export as Python")
    expect(dialog.get_by_text("Preparing the file")).to_have_count(0)
    return dialog


def use_provider(root: Path, kind: str) -> None:
    """Both models of the project come from a hosted service with a key."""
    config = root / "texo.toml"
    text = config.read_text(encoding="utf-8")
    for alias in ("fast", "smart"):
        assert f'\n{alias} = "ollama:llama3.2"' in text
        text = text.replace(f'\n{alias} = "ollama:llama3.2"', f'\n{alias} = "hosted:model-1"')
    text += f'\n[providers.hosted]\nkind = "{kind}"\napi_key = "secret:openai"\n'
    config.write_text(text, encoding="utf-8")
    for flow in (root / "workflows").glob("*.flow.yaml"):
        text = flow.read_text(encoding="utf-8")
        if "permissions:" not in text:
            flow.write_text(text + "permissions: {secrets: [openai]}\n", encoding="utf-8")


def written(dialog: Locator) -> Locator:
    """The heading that says where the file is now."""
    return dialog.get_by_role("heading", name=f"{FILE} is in ")


def test_a_workflow_is_exported(open_studio: Open, studio_root: Path, scheme: str) -> None:
    use_provider(studio_root, "openai_compat")
    page = open_studio(studio_root, path=FLOW, scheme=scheme)
    dialog = open_export(page)
    expect(dialog.get_by_role("heading", name="What the file leaves out")).to_be_visible()
    expect(dialog.get_by_role("region", name="The file's code")).to_contain_text(
        "from openai import"
    )
    expect(dialog.get_by_role("radio", name="OpenAI")).to_be_checked()
    assert not (studio_root / FILE).exists()
    shoot(page, "31-export", scheme)
    check(page)

    shown = dialog.get_by_role("region", name="The file's code").text_content()
    dialog.get_by_role("button", name="Write file").click()
    expect(written(dialog)).to_be_focused()
    expect(dialog).to_contain_text("OPENAI_API_KEY")
    commands = dialog.get_by_role("region", name="Run it from a terminal in that folder:")
    expect(commands).to_contain_text(f"python {FILE} --topic ...")
    assert (studio_root / FILE).read_text(encoding="utf-8") == shown
    shoot(page, "32-export-written", scheme, both=False)
    check(page)

    dialog.get_by_role("button", name="Done").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name="Export as Python")).to_be_focused()

    dialog = open_export(page)
    expect(dialog).to_contain_text("is there already, from an earlier export")
    shoot(page, "33-export-replace", scheme, both=False)
    check(page)
    (studio_root / FILE).write_text(f"{shown}\n# mine\n", encoding="utf-8")
    dialog.get_by_role("button", name="Replace file").click()
    expect(written(dialog)).to_be_visible()
    assert (studio_root / FILE).read_text(encoding="utf-8") == shown


def test_the_reasons_lead_to_their_step(open_studio: Open, studio_root: Path, scheme: str) -> None:
    flow = studio_root / "workflows" / "price_check.flow.yaml"
    flow.write_text(PRICE_CHECK, encoding="utf-8")
    use_provider(studio_root, "anthropic")
    page = open_studio(studio_root, path="/?flow=price_check", scheme=scheme)
    dialog = open_export(page)
    expect(dialog).to_contain_text("This workflow cannot be written for the Anthropic SDK yet.")
    reasons = dialog.get_by_role("list", name="Problems")
    expect(reasons.get_by_role("listitem")).to_have_count(1)
    dialog.get_by_role("radio", name="OpenAI").check(force=True)
    expect(reasons.get_by_role("listitem")).to_have_count(2)
    expect(dialog.get_by_role("button", name="Write file")).to_have_count(0)
    shoot(page, "34-export-impossible", scheme, both=False)
    check(page)
    reasons.get_by_role("button", name="Show Fetch").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("heading", name="Step", exact=True)).to_be_focused()
    expect(page.get_by_role("heading", name="Fetch")).to_be_visible()


def test_a_file_of_ones_own_stays(open_studio: Open, studio_root: Path, scheme: str) -> None:
    (studio_root / FILE).write_text("print('mine')\n", encoding="utf-8")
    page = open_studio(studio_root, path=FLOW, scheme=scheme)
    dialog = open_export(page)
    expect(dialog.get_by_role("list", name="Problems")).to_contain_text(
        "it was not written by an export"
    )
    expect(dialog.get_by_role("region", name="The file's code")).to_contain_text(
        "from openai import"
    )
    expect(dialog.get_by_role("button", name="Write file")).to_have_count(0)
    expect(dialog.get_by_role("button", name="Replace file")).to_have_count(0)
    shoot(page, "35-export-in-the-way", scheme, both=False)
    check(page)
    (studio_root / FILE).rename(studio_root / "mine.py")
    dialog.get_by_role("button", name="Check again").click()
    dialog.get_by_role("button", name="Write file").click()
    expect(written(dialog)).to_be_visible()


def test_a_workflow_that_changed_is_shown_again(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    open_studio.requests_may_fail = True  # the browser logs the refused request
    dialog = open_export(page)
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("Write three questions", "Write four questions"), encoding="utf-8")
    dialog.get_by_role("button", name="Write file").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Nothing was written")
    assert not (studio_root / FILE).exists()
    shoot(page, "36-export-changed", "light", both=False)
    again = dialog.get_by_role("button", name="Load it again")
    expect(again).to_be_focused()  # the pressed button stays, with the next thing to do
    again.press("Enter")
    expect(dialog.get_by_role("heading", name="Export as Python")).to_be_focused()
    code = dialog.get_by_role("region", name="The file's code")
    expect(code).to_contain_text("Write four questions")
    dialog.get_by_role("button", name="Write file").click()
    expect(written(dialog)).to_be_visible()
    assert "Write four questions" in (studio_root / FILE).read_text(encoding="utf-8")


def test_only_a_saved_workflow_is_exported(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    button = page.get_by_role("banner").get_by_role("button", name="Export as Python")
    expect(button).to_be_enabled()
    step(page, "Plan").click()
    page.get_by_role("textbox", name="Prompt", exact=True).fill("Write five questions.")
    expect(button).to_be_disabled()
    expect(button).to_have_attribute("title", "Save your changes first: the saved file is exported")
    page.keyboard.press("Control+s")
    expect(button).to_be_enabled()
    expect(open_export(page).get_by_role("region", name="The file's code")).to_contain_text(
        "Write five questions."
    )


def test_the_keyboard_is_enough(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    button = page.get_by_role("banner").get_by_role("button", name="Export as Python")
    button.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Export as Python")
    code = dialog.get_by_role("region", name="The file's code")
    expect(code).to_be_visible()
    expect(dialog.get_by_role("heading", name="Export as Python")).to_be_focused()
    reached = []
    for _ in range(6):
        page.keyboard.press("Tab")
        reached.append(
            page.evaluate(
                "(e => e.ariaLabel || (e.labels ? e.labels[0]?.textContent : '') || e.textContent)"
                "(document.activeElement)"
            )
        )
    around = ["Close", "About this file", "OpenAI", "Copy code", "The file's code", "Write file"]
    assert reached == around
    dialog.get_by_role("button", name="Copy code").press("Enter")
    expect(dialog.get_by_role("status").filter(has_text="Copied.")).to_have_count(1)
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.replace("\r\n", "\n") == code.text_content()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(button).to_be_focused()


def test_the_sdk_is_a_choice(open_studio: Open, studio_root: Path) -> None:
    """It starts with the one that the workflow's models belong to."""
    use_provider(studio_root, "anthropic")
    page = open_studio(studio_root, path=FLOW)
    dialog = open_export(page)
    code = dialog.get_by_role("region", name="The file's code")
    expect(code).to_contain_text("from anthropic import")
    expect(dialog.get_by_role("radio", name="Anthropic")).to_be_checked()
    shoot(page, "38-export-choice", "light")
    dialog.get_by_role("radio", name="Google Gen AI").check(force=True)
    expect(dialog).to_contain_text("This workflow cannot be written for the Google Gen AI SDK yet.")
    problems = dialog.get_by_role("list", name="Problems")
    expect(problems).to_contain_text("Export it for the Anthropic SDK instead.")
    expect(code).to_have_count(0)
    expect(dialog.get_by_role("button", name="Write file")).to_have_count(0)
    dialog.get_by_role("radio", name="Anthropic").check(force=True)
    expect(code).to_be_visible()
    dialog.get_by_role("button", name="Write file").click()
    expect(dialog.get_by_role("heading", name="weekly_brief_anthropic.py is in ")).to_be_focused()
    expect(dialog).to_contain_text("ANTHROPIC_API_KEY")
    assert (studio_root / "weekly_brief_anthropic.py").is_file()


def test_everything_fits_a_small_window(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    for width, height in ((720, 450), (390, 720)):
        page.set_viewport_size({"width": width, "height": height})
        dialog = open_export(page)
        write = dialog.get_by_role("button", name="Write file")
        expect(write).to_be_in_viewport(ratio=1)
        for name in ("OpenAI", "Anthropic", "Google Gen AI"):  # words, not empty places
            assert dialog.get_by_text(name, exact=True).bounding_box()["width"] > 30
        page.screenshot(path=SCREENS / f"37-export-small-{width}-top.png")
        assert page.evaluate(CUT_OFF) == []
        code = dialog.get_by_role("region", name="The file's code")
        code.scroll_into_view_if_needed()
        assert code.bounding_box()["height"] > 200
        page.mouse.move(0, 0)
        page.screenshot(path=SCREENS / f"37-export-small-{width}.png")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
