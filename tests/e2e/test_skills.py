"""Skills in the form of an agent."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Open
from tests.e2e.test_screens import shoot

DESCRIPTION = (
    "How our shop writes. Use it for every text that a customer will read, and also for the signs "
    "in the window."
)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_agent_gets_a_skill(open_studio: Open, studio_root: Path, scheme: str) -> None:
    for name, header in {
        "house-style": f"---\nname: house-style\ndescription: {DESCRIPTION}\n---\n",
        "left-over": "",
    }.items():
        folder = studio_root / ".agents" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"{header}Write short sentences.\n", encoding="utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    page.get_by_label("Library").get_by_role("button", name="Brief writer").first.click()
    form = page.get_by_role("complementary", name="Inspector")
    form.get_by_role("button", name="Edit agent").click()
    form.get_by_text("More settings").click()
    skill = form.get_by_role("checkbox", name="house-style How our shop writes.")
    skill.check()
    why = "SKILL.md of the skill 'left-over' does not start with a header."
    expect(form.get_by_role("checkbox", name=f"left-over {why}")).to_be_visible()
    skill.scroll_into_view_if_needed()
    shoot(page, "22-skills", scheme, both=False)
    form.get_by_role("button", name="Save").click()
    form.get_by_role("button", name="Save in 1 workflow").click()
    expect(form.get_by_role("button", name="Edit agent")).to_be_visible()
    expect(form.get_by_text("house-style", exact=True)).to_be_visible()
    agent = studio_root / "agents" / "brief_writer.agent.yaml"
    assert "house-style" in agent.read_text(encoding="utf-8")
