"""The wizard in the Studio: three questions lead to a template, offline and by keyboard."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.conftest import Open, step
from texoflow.cli.scaffold import init_project


def test_the_wizard_opens_the_recommended_template(open_studio: Open, tmp_path: Path) -> None:
    root = tmp_path / "corner-shop"
    init_project(root, None)
    page = open_studio(root)
    page.get_by_role("button", name="Help me choose").press("Enter")
    expect(page.get_by_role("heading", name="Find the right template")).to_be_focused()

    # An unanswered question is named, and gets the focus.
    send = page.get_by_role("button", name="Recommend a template")
    expect(send).to_be_enabled()  # once the questions have loaded
    send.press("Enter")
    expect(page.get_by_text("Choose one.")).to_have_count(3)
    first = page.get_by_role("radio", name="Sort requests and send each to the right agent")
    expect(first).to_be_focused()

    first.press("ArrowDown")
    expect(
        page.get_by_role("radio", name="Research something, then write about it")
    ).to_be_checked()
    page.get_by_role("radio", name="Answer questions from my files").check()
    page.get_by_role("radio", name="Personal or confidential").check()
    page.get_by_role("radio", name="Nothing: run models on this computer").check()
    send.press("Enter")
    expect(page.get_by_role("heading", name="Single agent with a tool")).to_be_focused()
    expect(page.get_by_text("no model provider sees the data")).to_be_visible()
    page.get_by_role("button", name="Add Questions over a folder").press("Enter")

    # The template's tool is registered too, so the workflow is ready to run.
    expect(step(page, "Folder answerer")).to_be_visible()
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    assert "[tools.read_folder]" in (root / "texo.toml").read_text("utf-8")


def test_unsaved_changes_are_not_left_behind(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    step(page, "Approve").focus()
    page.keyboard.press("Shift+ArrowDown")
    page.get_by_role("tab", name="Templates").click()
    page.get_by_role("button", name="Help me choose").click()
    notice = page.get_by_role("alert").filter(has_text="changes that are not saved")
    expect(notice).to_be_visible()
    expect(step(page, "Approve")).to_be_visible()
    notice.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Add Hello").click()
    expect(page.get_by_role("button", name="Stay here")).to_be_visible()
    expect(step(page, "Approve")).to_be_visible()


def test_a_notice_about_unsaved_changes_goes_when_they_are_saved(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    notice = page.get_by_role("alert").filter(has_text="changes that are not saved")
    saved = page.get_by_role("button", name="Saved")
    message = page.get_by_role("complementary", name="Inspector").get_by_label(
        "Message", exact=True
    )
    step(page, "Approve").click()

    message.fill("Send it?")
    page.get_by_role("button", name="New workflow").click()
    expect(notice).to_be_visible()
    page.keyboard.press("Control+s")
    expect(saved).to_be_visible()
    expect(notice).to_have_count(0)

    message.fill("Send it now?")
    page.get_by_label("Workflow", exact=True).select_option("support_triage")
    expect(notice).to_be_visible()
    page.keyboard.press("Control+s")
    expect(saved).to_be_visible()
    expect(notice).to_have_count(0)
    expect(step(page, "Approve")).to_be_visible()
    # It was answered: the next change does not bring it back.
    message.fill("Really send it?")
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_visible()
    expect(notice).to_have_count(0)


def test_files_a_template_found_already_there_are_named(
    open_studio: Open, studio_root: Path
) -> None:
    mine = studio_root / "agents" / "folder_answerer.agent.yaml"
    mine.write_text(
        "version: 1\nid: folder_answerer\nname: Mine\ndescription: Mine.\n"
        "task: Mine.\nmodel: fast\n",
        "utf-8",
    )
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("tab", name="Templates").click()
    page.get_by_role("button", name="Add Questions over a folder").click()
    notice = page.get_by_role("alert").filter(has_text="were in the project already")
    expect(notice).to_contain_text("agents/folder_answerer.agent.yaml")
    assert "name: Mine" in mine.read_text("utf-8")
    notice.get_by_role("button", name="Close").click()
    expect(notice).to_have_count(0)
