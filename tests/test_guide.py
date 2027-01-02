"""The guide is true: its files load, its commands and options exist, and its links lead somewhere.

A code block whose first line is a comment with a file name is a file of the page's example project.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer.main

from texoflow import Agent, Workflow, load
from texoflow.cli import app, commands, mcp
from texoflow.cli.scaffold import project_toml
from texoflow.errors import CompileError
from texoflow.mcp import folders
from texoflow.project import Project, ProjectConfig
from texoflow.providers import FakeProvider, tool_call
from texoflow.providers.fake import Scripted
from texoflow.providers.pricing import bundled
from texoflow.spec import AgentSpec, FlowSpec, parse_yaml, validate
from texoflow.spec.agent import AgentBody
from texoflow.spec.common import Permissions
from texoflow.spec.nodes import LlmNode
from texoflow.spec.tests import FlowTests

ROOT = Path(__file__).parents[1]
PAGES = [
    ROOT / "README.md",
    *(ROOT / f"{n}.md" for n in ("CONTRIBUTING", "SECURITY", "GOVERNANCE", "CODE_OF_CONDUCT")),
    *sorted((ROOT / "guide").glob("*.md")),
]
BLOCK = re.compile(r"^( *)```(\w+)\n(.*?)^ *```$", re.MULTILINE | re.DOTALL)
LINK = re.compile(r"\]\(([^)\s]+)\)")
PICTURE = re.compile(r'\bsrc(?:set)?="([^"\s]+)"')
HOME = "https://github.com/texoflow/texoflow/blob/main/"
PICTURES = "https://raw.githubusercontent.com/texoflow/texoflow/main/"


def blocks(page: Path, language: str) -> Iterator[str]:
    for indent, kind, text in BLOCK.findall(page.read_text(encoding="utf-8")):
        if kind == language:
            yield re.sub(rf"^{indent}", "", text, flags=re.MULTILINE)


def named(page: Path, language: str) -> dict[str, str]:
    """The blocks that are files, by path."""
    found = {}
    for text in blocks(page, language):
        if match := re.match(r"# (\S+\.(?:yaml|py))\n", text):
            found[match[1]] = text
    return found


def anchors(page: Path) -> set[str]:
    titles = re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", t.lower()).replace(" ", "-") for t in titles}


def settings(page: Path) -> ProjectConfig:
    """Models for the examples, and the tools the page adds in its texo.toml blocks."""
    tools: dict[str, Any] = {}
    for text in blocks(page, "toml"):
        tools |= tomllib.loads(text).get("tools", {})
    return ProjectConfig.model_validate(
        {
            "providers": {"local": {"kind": "openai_compat", "base_url": "http://127.0.0.1:1/v1"}},
            "models": {"fast": "local:small", "smart": "local:large"},
            "tools": tools,
        }
    )


@pytest.fixture
def example(tmp_path: Path) -> Any:
    """``example("guide/x.md")`` -> the page's files in a folder, and a loader for its workflows."""

    def build(name: str) -> Any:
        page = ROOT / name
        (tmp_path / "texo.toml").write_text("[project]\n", encoding="utf-8")
        for path, text in (named(page, "yaml") | named(page, "python")).items():
            file = tmp_path / path
            file.parent.mkdir(exist_ok=True)
            file.write_text(text, encoding="utf-8")
        project = Project(root=tmp_path, config=settings(page))

        def flow(flow_name: str, answers: list[Scripted]) -> Workflow:
            path = tmp_path / "workflows" / f"{flow_name}.flow.yaml"
            return load(path, project=project, provider=FakeProvider(answers))

        return flow

    return build


def ids(page: Path) -> str:
    return page.name if page.parent == ROOT else f"guide/{page.name}"


@pytest.mark.parametrize("page", PAGES, ids=ids)
def test_links_lead_somewhere(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    for link in LINK.findall(text) + PICTURE.findall(text):
        target, _, anchor = link.partition("#")
        for start in (HOME, PICTURES):
            target = target.replace(start, f"{ROOT.as_posix()}/")
        if target.startswith("https://"):
            continue
        file = (page.parent / target).resolve() if target else page
        assert file.is_file(), f"{page.name}: {link}"
        assert not anchor or anchor in anchors(file), f"{page.name}: {link}"


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_the_logo_has_the_shapes_of_the_icon(mode: str) -> None:
    """The threads are drawn in several files; a change to one has to reach the others."""
    icon = (ROOT / "frontend/public/favicon.svg").read_text(encoding="utf-8")
    threads = re.findall(r' d="([^"]+)"', icon)
    assert len(threads) == 2
    for file in (f"guide/images/logo-{mode}.svg", "frontend/src/panels/TopBar.tsx"):
        text = (ROOT / file).read_text(encoding="utf-8")
        assert all(shape in text for shape in threads), file


@pytest.mark.parametrize("page", PAGES, ids=ids)
def test_commands_are_real(page: Path) -> None:
    root: Any = typer.main.get_command(app)
    lines = [line for text in blocks(page, "bash") for line in text.splitlines()]
    for line in (line.removeprefix("uv run ") for line in lines):
        words = re.sub(r"'[^']*'|\"[^\"]*\"", "text", line).split()
        if words[:1] != ["texo"] or words[1] == "--version":
            continue
        command, rest = root.commands[words[1]], words[2:]
        if hasattr(command, "commands"):
            command, rest = command.commands[rest[0]], rest[1:]
        known = {o for p in command.params for o in (*p.opts, *p.secondary_opts)}
        assert {w for w in rest if w.startswith("-")} <= known, line


@pytest.mark.parametrize("page", PAGES, ids=ids)
def test_files_are_valid(page: Path, tmp_path: Path) -> None:
    for path, text in named(page, "yaml").items():
        model = (
            AgentSpec
            if path.endswith(".agent.yaml")
            else FlowSpec
            if path.endswith(".flow.yaml")
            else FlowTests
        )
        validate(model, parse_yaml(text))
    for text in blocks(page, "toml"):
        ProjectConfig.model_validate(tomllib.loads(text))
    for text in blocks(page, "yaml"):
        data: Any = parse_yaml(text)
        if "jobs" in data:  # for GitHub Actions: only by commit, as in this repository
            assert all(re.search(r"@[0-9a-f]{40} # v\d", u) for u in re.findall("uses: .+", text))
        elif "version" not in data and "permissions" in data:
            validate(Permissions, data["permissions"])


@pytest.mark.parametrize("page", PAGES, ids=ids)
def test_python_uses_what_exists(page: Path) -> None:
    calls = {
        "load": load,
        "Agent": Agent,
        "FakeProvider": FakeProvider,
        "resume": Workflow.resume,
        "aresume": Workflow.aresume,
    }
    for text in blocks(page, "python"):
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("texoflow"):
                module = importlib.import_module(node.module or "")
                assert all(hasattr(module, name.name) for name in node.names), ast.unparse(node)
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name in calls:
                    known = set(inspect.signature(calls[name]).parameters)
                    assert {k.arg for k in node.keywords} <= known, ast.unparse(node)


def test_the_workflow_in_the_readme_runs(example: Any) -> None:
    flow = example("README.md")("reply", ["We will send new needles."])
    paused = flow.run(message="My kit came without needles.")
    assert paused.status == "paused"
    done = flow.resume(paused.run_id, approved=True, seal=paused.pending[0].seal)
    assert done.raise_for_status().outputs == {"reply": "We will send new needles."}


def test_the_workflows_page_runs(example: Any) -> None:
    flow = example("guide/workflows.md")
    feedback = flow("feedback", [{"kind": "complaint"}, "Sorry. The needles are on their way."])
    assert feedback.run(message="No needles").raise_for_status().outputs == {
        "kind": "complaint",
        "reply": "Sorry. The needles are on their way.",
    }
    praise = flow("feedback", [{"kind": "praise"}]).run(message="Lovely").raise_for_status()
    assert praise.outputs == {"kind": "praise", "reply": None}

    contract = flow("contract", ["risks", "costs", "both"]).run(contract="...")
    assert contract.raise_for_status().outputs == {"summary": "both"}

    bad, good = {"good": False, "advice": "Shorter."}, {"good": True, "advice": ""}
    review = flow("review", ["one", bad, "two", good])
    assert review.run(brief="Kits").raise_for_status().outputs == {"text": "two"}

    titles = flow("titles", ["A", "B"]).run(articles=["x", "y"]).raise_for_status()
    assert sorted(t["text"] for t in titles.outputs["titles"]) == ["A", "B"]

    publish = flow("publish", []).run(title="Kits")
    assert publish.status == "paused"
    assert publish.pending[0].message == "Publish this title?"
    assert flow("sturdy", ["Short."]).run(text="Long").raise_for_status().outputs == {
        "summary": "Short."
    }


def test_the_test_in_the_python_page_passes(
    example: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    example("guide/workflows.md")
    (tmp_path / "texo.toml").write_text(
        '[providers.local]\nkind = "openai_compat"\nbase_url = "http://127.0.0.1:1/v1"\n'
        '[models]\nfast = "local:a"\nsmart = "local:b"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    (code,) = [t for t in blocks(ROOT / "guide" / "python.md", "python") if "def test_" in t]
    (tmp_path / "example_from_guide.py").write_text(code, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("example_from_guide", "example_from_guide.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.test_a_complaint_gets_a_reply()


def test_the_agents_page_fits_together(example: Any, tmp_path: Path) -> None:
    """Its agents, tools and settings make one project that loads, as the page says it does."""
    flow = example("guide/agents.md")
    path = tmp_path / "workflows" / "all.flow.yaml"
    path.write_text(
        "version: 1\nname: all\ninputs: {q: {type: string}}\nnodes:\n"
        "  a: {type: agent, agent: shopkeeper, input: $inputs.q}\n"
        "  b: {type: tool, tool: forecast, input: {city: Pune}}\n"
        "  c: {type: tool, tool: search, input: {query: wool}}\n"
        "edges: [[a, b], [b, c]]\npermissions:\n  secrets: [weather]\n"
        "  network: [api.search.example.com, api.weather.example.com]\n",
        encoding="utf-8",
    )
    flow("all", [])


def test_the_first_tool_runs_as_shown(example: Any) -> None:
    answer = {"answer": "Yes, 12 pairs.", "in_stock": True}
    flow = example("guide/agents.md")(
        "ask_shop", [tool_call("find_item", words="4 mm needles"), answer]
    )
    result = flow.run(question="Do you have 4 mm needles?").raise_for_status()
    assert result.outputs == {"answer": "Yes, 12 pairs."}
    asked = flow.runtime.providers.default.calls[-1].messages[-1].content
    assert '"needles 4 mm"' in asked, "the model is told what the tool found"


def test_the_mcp_page_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Its server, settings, workflow and test are typed in as they stand there, and trusted."""
    monkeypatch.setattr(folders, "_home", lambda: tmp_path / "home")
    page, root = ROOT / "guide" / "mcp.md", tmp_path / "project"
    for path, text in (named(page, "yaml") | named(page, "python")).items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    (root / "texo.toml").write_text(next(blocks(page, "toml")), encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setattr(mcp, "_at_a_terminal", lambda: True)
    monkeypatch.setattr(mcp, "_ask", lambda question: True)
    assert mcp.decide("shop", []) == 0
    assert "| How many of each item are left. Takes words" in capsys.readouterr().out
    flow = load(root / "workflows" / "stock.flow.yaml", project=Project.load(root))
    found = flow.run(words="wool needles").raise_for_status().outputs["found"]
    assert found == {"needles 4 mm": 12, "needles 5 mm": 3, "blue wool": 0}
    mcp.untrust("shop")
    assert commands.test([]) == 0


def test_the_skills_page_runs(example: Any, tmp_path: Path) -> None:
    flow_of = example("guide/skills.md")
    skill = tmp_path / ".agents" / "skills" / "house-style" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(next(blocks(ROOT / "guide" / "skills.md", "markdown")), encoding="utf-8")
    flow = flow_of("answer", [tool_call("load_skill", skill="house-style"), "You can."])
    assert flow.run(question="May I?").raise_for_status().outputs == {"text": "You can."}
    provider = flow.runtime.providers.default
    assert "Never promise a delivery date" in provider.calls[-1].messages[-1].content


def test_the_prompt_flow_page_runs(example: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    flow = example("guide/from-prompt-flow.md")("reply", ["On Monday."])
    result = flow.run(question="When was it sent?", order_id="7").raise_for_status()
    assert result.outputs == {"answer": "On Monday."}
    assert "sent on Monday" in flow.runtime.providers.default.calls[0].messages[-1].content


def test_the_models_named_have_a_price() -> None:
    kinds = {"openai": "openai_compat", "anthropic": "anthropic", "gemini": "gemini"}
    texts = [text for page in PAGES for text in blocks(page, "toml")]
    named = re.findall(
        r'= "(openai|anthropic|gemini):(.+)"', "\n".join([*texts, project_toml("x")])
    )
    assert {provider for provider, _ in named} == set(kinds)
    for provider, model in named:
        assert model in bundled()[kinds[provider]], model


def test_the_way_out_of_the_dangerous_mix_loads(tmp_path: Path) -> None:
    """The refused workflow gives the message on the page, and the one shown instead is accepted."""
    page = ROOT / "guide" / "troubleshooting.md"
    split = named(page, "yaml")["workflows/answer.flow.yaml"]
    tool = {"function": "customers:x"}
    tools = {
        "find_customer": {**tool, "reads_private": True},
        "send_email": {**tool, "outbound": True},
    }
    config = settings(page).model_dump() | {"tools": tools}
    project = Project(root=tmp_path, config=ProjectConfig.model_validate(config))
    (tmp_path / "agents").mkdir()
    agent = "version: 1\nid: helper\nname: Helper\ndescription: d\ntask: t\nmodel: fast\ntools: "
    helper = tmp_path / "agents" / "helper.agent.yaml"
    file = tmp_path / "answer.flow.yaml"
    file.write_text(split, encoding="utf-8")
    helper.write_text(f"{agent}[find_customer]\n", encoding="utf-8")
    load(file, project=project, provider=FakeProvider())

    helper.write_text(f"{agent}[find_customer, send_email]\n", encoding="utf-8")
    head = split[: split.index("  sender:")]
    step = "nodes:\n  help: {type: agent, agent: helper, input: $inputs.ticket}\n"
    file.write_text(head + step, encoding="utf-8")
    fresh = Project(root=tmp_path, config=project.config)
    with pytest.raises(CompileError) as refused:
        load(file, project=fresh, provider=FakeProvider())
    assert refused.value.message in page.read_text(encoding="utf-8")


def test_the_export_page_shows_what_is_written() -> None:
    written = ROOT / "tests" / "export" / "expected" / "review_loop_openai.txt"
    [shown] = [
        text
        for text in blocks(ROOT / "guide" / "export.md", "python")
        if text.startswith("async def run(")
    ]
    assert shown in written.read_text(encoding="utf-8")


def test_the_reference_pages_are_up_to_date() -> None:
    spec = importlib.util.spec_from_file_location(
        "make_reference", ROOT / "scripts" / "make_reference.py"
    )
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    for name, page in script.PAGES.items():
        written = (ROOT / "guide" / name).read_text(encoding="utf-8")
        assert written == page(), "run: uv run python scripts/make_reference.py"
    assert not re.search(r"^\| `[^|]*\|\s*\|$", script.PAGES["cli.md"](), re.MULTILINE), "no help"
    models = {AgentBody, FlowSpec, LlmNode}  # a renamed field leaves no explanation behind
    for model in models:
        named_here = {k.split(".")[1] for k in script.ABOUT if k.startswith(f"{model.__name__}.")}
        assert named_here <= {f.alias or n for n, f in model.model_fields.items()}


def test_every_public_file_is_in_git() -> None:
    """The guide links to files; one that is ignored would be missing on GitHub."""
    done = subprocess.run(  # noqa: S603 - a fixed command, no shell
        ["git", "check-ignore", *(str(p) for p in PAGES), str(ROOT / "guide" / "images")],  # noqa: S607 - git from PATH
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == "", f"ignored by Git: {done.stdout} ({sys.platform})"
