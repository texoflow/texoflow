"""texo.toml: providers, model aliases, tools, path safety and agent discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from texoflow.errors import SpecError
from texoflow.project import ModelRef, Project


def write_project(root: Path, toml: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "texo.toml").write_text(toml, encoding="utf-8")
    return root


def test_fixture_project_loads(project: Project) -> None:
    assert project.config.project.name == "fixture"
    assert project.config.providers["openai"].secret == "openai"
    assert project.config.providers["ollama"].secret is None
    assert project.config.tools["web_search"].outbound is True


def test_resolve_alias_and_direct_models(project: Project) -> None:
    assert project.resolve_model("fast") == ModelRef("openai", "gpt-4.1-mini", alias="fast")
    assert project.resolve_model("ollama:qwen3") == ModelRef("ollama", "qwen3", alias=None)
    assert project.resolve_model("nope") is None
    assert project.resolve_model("unknown:model") is None


def test_raw_api_key_is_refused(tmp_path: Path) -> None:
    root = write_project(
        tmp_path, '[providers.openai]\nkind = "openai_compat"\napi_key = "sk-live-123"\n'
    )
    with pytest.raises(SpecError) as exc:
        Project.load(root)
    assert "never hold the key" in exc.value.message
    assert "texo secrets set" in exc.value.message
    assert "sk-live-123" not in str(exc.value)


def test_bad_secret_name(tmp_path: Path) -> None:
    root = write_project(tmp_path, '[providers.x]\nkind = "fake"\napi_key = "secret:bad name"\n')
    with pytest.raises(SpecError, match="secret name"):
        Project.load(root)


def test_model_alias_must_name_a_provider(tmp_path: Path) -> None:
    root = write_project(tmp_path, '[models]\nfast = "gpt-4"\n')
    with pytest.raises(SpecError, match="provider:model"):
        Project.load(root)


def test_tool_function_must_be_an_import_path(tmp_path: Path) -> None:
    root = write_project(tmp_path, "[tools.x]\nfunction = \"os.system('ls')\"\n")
    with pytest.raises(SpecError, match=r"package\.module:function"):
        Project.load(root)


def test_toml_syntax_error(tmp_path: Path) -> None:
    root = write_project(tmp_path, "[models\n")
    with pytest.raises(SpecError, match="not valid TOML"):
        Project.load(root)


def test_find_walks_up_to_texo_toml(tmp_path: Path) -> None:
    root = write_project(tmp_path / "app", "")
    nested = root / "workflows" / "deep"
    nested.mkdir(parents=True)
    assert Project.find(nested).root == root.resolve()
    assert Project.find(nested / "x.flow.yaml").root == root.resolve()


def test_find_without_project_says_run_init(tmp_path: Path) -> None:
    with pytest.raises(SpecError) as exc:
        Project.find(tmp_path)
    assert exc.value.fix == "Run 'texo init' in your project folder."


def test_resolve_path_stays_inside(project: Project) -> None:
    assert project.resolve_path("prompts/classify.md") == project.root / "prompts" / "classify.md"
    assert project.resolve_path("../outside.md") is None
    assert project.resolve_path("prompts/../../outside.md") is None
    assert project.resolve_path(str(Path.cwd().anchor) + "etc/passwd") is None


def test_agents_are_discovered(project: Project) -> None:
    assert set(project.agents()) == {
        "researcher",
        "billing_agent",
        "tech_agent",
        "writer",
        "critic",
    }
    assert project.agents() is project.agents()  # cached


def test_bad_agent_files_are_all_reported(tmp_path: Path) -> None:
    root = write_project(tmp_path, "")
    (root / "agents").mkdir()
    (root / "agents" / "a.agent.yaml").write_text("version: 1\nid: a\n", encoding="utf-8")
    (root / "agents" / "b.agent.yaml").write_text(
        "version: 1\nid: c\nname: B\ndescription: d\ntask: t\nmodel: m\n", encoding="utf-8"
    )
    with pytest.raises(SpecError) as exc:
        Project(root=root).agents()
    files = {d.file.name for d in exc.value.diagnostics if d.file}
    assert files == {"a.agent.yaml", "b.agent.yaml"}


def test_add_agent_registers_in_memory(project: Project) -> None:
    from texoflow.spec import AgentSpec, new_document

    agent = AgentSpec(version=1, id="extra", name="E", description="d", task="t", model="fast")
    project.add_agent(new_document(agent, project.root / "agents" / "extra.agent.yaml"))
    assert "extra" in project.agents()
