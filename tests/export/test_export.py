"""What an exported file looks like, what is refused, and what a person is told first."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.export.conftest import AGENTS, Town, imported
from texoflow import load
from texoflow.cli.scaffold import add_template, templates
from texoflow.errors import SpecError, TexoError
from texoflow.export.check import losses, reasons_to_stop
from texoflow.export.file import export_workflow
from texoflow.export.targets import TARGETS, target_named
from texoflow.export.writing import check_place, write_exported

EXPECTED = Path(__file__).parent / "expected"
HELPERS = "# ---------------------------------------------------------------- Helpers"
SIMPLE = """
inputs: {text: {type: string}}
outputs: {a: {type: string, from: $first.text}}
nodes: {first: {type: llm, model: fast, prompt: Go., input: $inputs.text}}
"""


def ruff(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - our own interpreter with fixed arguments
        [sys.executable, "-m", "ruff", *arguments], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("name", sorted(templates()))
def test_templates_read_well(name: str, town: Town) -> None:
    """The part of each file that is about its workflow, for a person to look at in a change.

    Run with TEXO_UPDATE=1 to write the files anew, then read the difference.
    """
    add_template(town.root, name)
    exported = town.export(town.root / "workflows" / f"{name}.flow.yaml")
    own = exported.text.partition(HELPERS)[0].rstrip() + "\n"
    own = own.replace(town.server.url, "http://127.0.0.1:1/v1")
    own = own.replace(own.split("Written by Texo Flow ")[1].split()[0], "VERSION", 1)
    expected = EXPECTED / f"{name}_openai.txt"
    if os.environ.get("TEXO_UPDATE"):
        expected.parent.mkdir(exist_ok=True)
        expected.write_text(own, encoding="utf-8", newline="\n")
    assert own == expected.read_text(encoding="utf-8")


def test_files_are_tidy(town: Town) -> None:
    """Linted and laid out as their new owner's own tools would want them."""
    folder = town.root / "out"
    for name in templates():
        add_template(town.root, name)
        flow = town.root / "workflows" / f"{name}.flow.yaml"
        town.export(flow, folder / f"{name}_openai.py")
    done = ruff("check", "--isolated", "--extend-select=E501", "--line-length=100", str(folder))
    assert done.returncode == 0, done.stdout
    done = ruff("format", "--isolated", "--line-length", "100", "--diff", str(folder))
    assert done.returncode == 0, done.stdout


HOSTILE = [
    '"""',
    "'''",
    "\\",
    '"""\nimport os\nos.abort()\n"""',
    'x\\"""',
    "{text} {{ text }} {% raw %}",
    "\N{RIGHT-TO-LEFT OVERRIDE}abc",
    "a\u2028b\x85c",
    "tail\\",
    '"',
    "# comment\r\nraise SystemExit",
    "%s %(prog)s %",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_text_never_becomes_code(text: str, town: Town) -> None:
    """Descriptions, prompts and names may hold anything. In the file they stay text."""
    from texoflow.spec import parse_yaml
    from texoflow.spec.yamlio import dump_tree

    data = parse_yaml(f"version: 1\nname: town\n{SIMPLE}")
    data["description"] = text
    data["inputs"]["text"]["description"] = text
    data["inputs"]["text"]["default"] = text
    if "{" not in text:  # else it is a template, whose parts are filled in
        data["nodes"]["first"]["prompt"] = f"Go {text}"
    path = town.root / "workflows" / "town.flow.yaml"
    path.write_text(dump_tree(data), encoding="utf-8", newline="\n")
    exported = town.export(path)
    assert exported.text.isprintable() or all(
        character == "\n" or character.isprintable() for character in exported.text
    )
    plain = town.flow(SIMPLE, name="plain")
    # The same statements as without that text: it added none.
    assert _shape(exported.text) == _shape(town.export(plain).text)
    imported(exported)


def _shape(text: str) -> list[str]:
    tree = ast.parse(text)
    names = [type(node).__name__ for node in tree.body if not isinstance(node, ast.Import)]
    return names + sorted(
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    )


def test_names_that_python_uses(town: Town) -> None:
    """Steps and inputs may be named like keywords, builtins, or the file's own helpers."""
    path = town.flow(
        """
        inputs: {print: {type: string}, models: {type: string, default: m}, json: {type: integer}}
        outputs: {print: {type: string, from: $dict.text}, ask: {type: any, from: $ask}}
        nodes:
          dict: {type: llm, model: fast, prompt: Go., input: $inputs.print}
          ask: {type: transform, input: {run: $inputs.models}, template: "{{ run }}"}
          asyncio: {type: llm, model: smart, prompt: "{{ text }}", input: $dict}
          str: {type: transform, set: {len: $asyncio.text, n: $inputs.json}}
          run: {type: tool, tool: shout, input: {text: $str.len}}
        edges: [[dict, asyncio], [asyncio, str], [str, run]]
        """
    )
    import asyncio

    module = imported(town.export(path))
    given = {"print": "x", "models": "m", "json": 3}
    # Names the file uses itself get another ending. On the command line they stay as they are.
    taken = [name for name in module.run.__annotations__ if name != "return"]
    assert len(taken) == 3
    values = dict(zip(taken, given.values(), strict=True))
    result = load(path, checkpoints=False).run(given)
    assert result.status == "completed", result.error
    assert asyncio.run(module.run(**values)) == result.outputs
    done = start(town.root / "town_openai.py", "--print", "x", "--json", "3")
    assert done.returncode == 0, done.stderr


def test_only_the_helpers_it_needs(town: Town) -> None:
    text = town.export(town.flow(SIMPLE)).text
    unused = ("Agent", "Tool", "is_approved", "httpx2", "jinja2", "choose_agent", "with_retries")
    assert [name for name in unused if name in text] == []
    assert len(text.splitlines()) < 200


# ---------------------------------------------------------------- the file as a program


def start(path: Path, *arguments: str, **environment: str) -> subprocess.CompletedProcess[str]:
    keep = {k: v for k, v in os.environ.items() if not k.upper().endswith("_KEY")}
    return subprocess.run(  # noqa: S603 - our own interpreter and a file of this test
        [sys.executable, "-W", "error", str(path), *arguments],
        capture_output=True,
        encoding="utf-8",
        env=keep | environment,
        cwd=path.parents[1],
        timeout=60,
        check=False,
    )


def test_it_runs_as_a_program(town: Town) -> None:
    import json

    path = town.flow(SIMPLE)
    expected = load(path, checkpoints=False).run(text="नमस्ते").outputs
    done = start(town.export(path).path, "--text", "नमस्ते")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == expected
    done = start(town.root / "town_openai.py")
    assert done.returncode == 2
    assert "--text" in done.stderr
    town.server.status = lambda _: 401
    done = start(town.root / "town_openai.py", "--text", "x")
    assert done.returncode == 1


def test_a_key_comes_from_the_environment(town: Town) -> None:
    config = town.root / "texo.toml"
    text = config.read_text(encoding="utf-8")
    config.write_text(
        text.replace("base_url", 'api_key = "secret:my_provider"\nbase_url'), encoding="utf-8"
    )
    exported = town.export(town.flow(f"{SIMPLE}\npermissions: {{secrets: [my_provider]}}"))
    assert list(exported.environment) == ["LOCAL_API_KEY"]
    assert "my_provider" not in exported.text
    done = start(exported.path, "--text", "x")
    assert done.returncode == 1
    assert "LOCAL_API_KEY" in done.stderr
    assert "Traceback" not in done.stderr
    done = start(exported.path, "--text", "x", LOCAL_API_KEY="k-123")
    assert done.returncode == 0, done.stderr
    assert town.server.keys[-1] == "Bearer k-123"
    assert "k-123" not in done.stdout + done.stderr


# ---------------------------------------------------------------- refused, and left out


def test_models_of_another_provider(town: Town) -> None:
    config = town.root / "texo.toml"
    with config.open("a", encoding="utf-8") as file:
        file.write('\n[providers.other]\nkind = "anthropic"\napi_key = "secret:anthropic"\n')
    simple = f"{SIMPLE}\npermissions: {{secrets: [anthropic]}}"
    path = town.flow(simple.replace("model: fast", 'model: "other:claude-opus-5-6"'))
    with pytest.raises(SpecError) as stopped:
        export_workflow(load(path, checkpoints=False), "openai")
    [reason] = stopped.value.diagnostics
    assert "claude-opus-5-6" in reason.message
    assert "first" in reason.message
    assert 'kind = "openai_compat"' in reason.fix

    # As a second model it is left out, and that is said.
    spare = simple.replace("model: fast", 'model: fast, fallback_model: "other:claude-opus-5-6"')
    flow = load(town.flow(spare), checkpoints=False)
    exported = export_workflow(flow, "openai")
    assert "fallback" in {loss.code for loss in exported.losses}
    assert "with_retries" not in exported.text
    assert exported.text.count("claude-opus-5-6") == 1  # in the list of what is left out


def test_a_tool_that_needs_texo_flow(town: Town) -> None:
    with (town.root / "town_tools.py").open("a", encoding="utf-8") as file:
        file.write("\n\nasync def page(url, texo):\n    return await texo.fetch(url)\n")
    with (town.root / "texo.toml").open("a", encoding="utf-8") as file:
        file.write('\n[tools.page]\nfunction = "town_tools:page"\n')
        file.write('input_schema = { url = { type = "string" } }\n')
    path = town.flow(
        """
        inputs: {url: {type: string}}
        outputs: {page: {type: any, from: $page}}
        nodes: {page: {type: tool, tool: page, input: {url: $inputs.url}}}
        """
    )
    [reason] = reasons_to_stop(load(path, checkpoints=False), TARGETS["openai"])
    assert "'page' takes a 'texo' parameter" in reason.message


def test_what_is_left_out(town: Town) -> None:
    def codes(text: str) -> set[str]:
        flow = load(town.flow(text), checkpoints=False)
        return {loss.code for loss in losses(flow, TARGETS["openai"])}

    assert codes("nodes: {a: {type: transform, set: {x: 1}}}") == {"history", "risk_check"}
    assert codes(SIMPLE) == {"history", "risk_check", "limits"}
    assert "tool_code" in codes("nodes: {a: {type: tool, tool: numbers}}")
    assert "pause" in codes("nodes: {a: {type: human_approval, input: 1}}")
    assert "run_limits" in codes(f"{SIMPLE}\nlimits: {{max_steps: 9}}")


def test_an_unknown_target() -> None:
    with pytest.raises(TexoError, match="no export target 'cobol'"):
        target_named("cobol")


# ---------------------------------------------------------------- where it is written


def test_places_that_are_refused(town: Town) -> None:
    (town.root / "folder.py").mkdir()
    for name, reason in {
        "town.txt": "not a name for a Python file",
        "folder.py": "is a folder",
        "openai.py": "hide the Python module",
        "json.py": "hide the Python module",
        "town_tools.py": "not written by an export",
    }.items():
        with pytest.raises(TexoError, match=reason):
            check_place(town.root / name, replace=True)


def test_an_older_file_is_only_replaced_when_asked(town: Town) -> None:
    exported = town.export(town.flow(SIMPLE))
    with pytest.raises(TexoError, match="already exists"):
        write_exported(exported)
    exported.path.write_text(exported.text + "\n# mine\n", encoding="utf-8")
    write_exported(exported, replace=True)
    assert exported.path.read_text(encoding="utf-8") == exported.text


def test_a_file_outside_the_project(town: Town, tmp_path_factory: pytest.TempPathFactory) -> None:
    path = town.flow("nodes: {a: {type: tool, tool: numbers}}")
    place = tmp_path_factory.mktemp("elsewhere") / "town.py"
    exported = export_workflow(load(path, checkpoints=False), "openai", place)
    assert exported.beside == ("town_tools.py",)
    assert "Needed next to this file: town_tools.py." in exported.text
    assert str(town.root) not in exported.text


def test_agents_with_tools_are_described(town: Town) -> None:
    for agent_id, text in AGENTS.items():
        town.agent(agent_id, text)
    path = town.flow("nodes: {lead: {type: agent, agent: lead}}")
    text = town.export(path).text
    assert "tools=(SHOUT, BROKEN, NUMBERS)" in text
    assert '"helper": HELPER' in text
