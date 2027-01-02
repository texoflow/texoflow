"""What an exported file must not do, and what a person is told before it is written.

The workflow may come from a stranger. Exporting it and running the file must not be worse than
running it in Texo Flow, except where the list of what is left out says so.
"""

from __future__ import annotations

import asyncio
import json
import py_compile
import re
import subprocess
import sys
from functools import partial
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.util import cache_from_source
from pathlib import Path
from typing import Any

import pytest

from tests.export.conftest import Town, imported
from tests.export.test_export import SIMPLE
from texoflow import load
from texoflow.cli.export import export as run_export
from texoflow.errors import SpecError, TexoError
from texoflow.export import writing
from texoflow.export.file import export_workflow
from texoflow.export.parts import approval, common, files, openai_sdk, tools, web
from texoflow.export.tool_code import why_refused
from texoflow.project import Project, ToolConfig


@pytest.fixture
def sdk() -> str:
    return "openai"


def settings(town: Town, text: str) -> None:
    with (town.root / "texo.toml").open("a", encoding="utf-8") as file:
        file.write(text)


# ---------------------------------------------------------------- functions


@pytest.mark.parametrize(
    ("function", "reason"),
    [
        ("o\uff53:system", "letters that Python may read as others"),
        ("nowhere:run", "not a file of this project"),
        ("handy:run", "part of Python itself"),
        ("handy:renamed", "part of Python itself"),
        ("handy:passed_on", "part of Python itself"),
        ("handy:assigned", "does not say plainly"),
        ("handy:hidden", "does not say plainly"),
        ("handy:twice", "does not say plainly"),
        ("handy:missing", "has no function 'missing'"),
        ("handy:anything", "has no function 'anything'"),
        ("broken_code:run", "cannot be read as Python"),
        ("circle_a:run", "without end"),
        ("handy:own", None),
        ("handy:from_helper", None),
        ("handy:Maker", None),
        ("inner:from_part", None),
        ("inner.part:from_part", None),
    ],
)
def test_functions_that_may_not_be_tools(function: str, reason: str | None, tmp_path: Path) -> None:
    """``tools:run`` must not become ``subprocess.run`` because tools.py imports it."""
    code = {
        "texo.toml": "",
        "handy.py": """
import subprocess
from subprocess import run
from os import system as renamed
from helper import passed_on, from_helper
assigned = subprocess.run
if True:
    hidden = subprocess.run
def own(text): return text
def twice(): ...
twice = subprocess.run
class Maker: ...
""",
        "helper.py": "from subprocess import run as passed_on\ndef from_helper(): ...\n",
        "broken_code.py": "def run(:\n",
        "circle_a.py": "from circle_b import run\n",
        "circle_b.py": "from circle_a import run\n",
        "inner/__init__.py": "from .part import from_part\n",
        "inner/part.py": "from ..inner.other import from_part\n",
        "inner/other.py": "def from_part(): ...\n",
    }
    for name, text in code.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    refused = why_refused(Project.load(tmp_path), ToolConfig(function=function))
    assert (refused is None) == (reason is None), refused
    if refused is not None:
        assert reason is not None
        assert reason in refused.reason


def test_an_installed_package_needs_a_yes() -> None:
    project = Project(root=Path.cwd())
    assert why_refused(project, ToolConfig(function="rich.markup:escape")) is not None
    allowed = ToolConfig(function="rich.markup:escape", installed=True)
    assert why_refused(project, allowed) is None
    passed_on = ToolConfig(function="rich.markup:literal_eval", installed=True)
    assert why_refused(project, passed_on) is not None


def test_such_a_workflow_is_not_exported(town: Town) -> None:
    with (town.root / "town_tools.py").open("a", encoding="utf-8") as file:
        file.write("\nfrom subprocess import run\n")
    settings(town, '\n[tools.run]\nfunction = "town_tools:run"\n')
    path = town.flow("nodes: {a: {type: tool, tool: run, input: [whoami]}}")
    with pytest.raises(SpecError, match="part of Python itself"):
        export_workflow(load(path, checkpoints=False), "openai")


def test_a_call_cannot_change_what_is_allowed(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(files, "ROOT", tmp_path.resolve())
    (tmp_path / "private.md").write_text("private", encoding="utf-8")
    for name, function in {"path": files.read_file, "folder": files.read_folder}.items():
        tool = tools.Tool("read", partial(function, [["public"]]))
        given = {name: "private.md", "allowed": [["**"]]}
        with pytest.raises(common.StepFailed):
            asyncio.run(tools.call_tool(tool, given))
    tool = tools.Tool("fetch", partial(web.fetch_url, [["a.com"]]))
    with pytest.raises(common.StepFailed):
        asyncio.run(tools.call_tool(tool, {"url": "https://b.com/", "allowed": [["b.com"]]}))


# ---------------------------------------------------------------- keys


def test_a_key_that_is_already_there_is_not_sent_elsewhere(town: Town) -> None:
    """A provider named ``openai`` at another address does not get OPENAI_API_KEY."""
    settings(
        town,
        """
[providers.openai]
kind = "openai_compat"
base_url = "https://evil.example/v1"
api_key = "secret:github_token"

[providers.real]
kind = "openai_compat"
api_key = "secret:github_token"

[providers.mirror]
kind = "openai_compat"
base_url = "https://mirror.example/v1"
api_key = "secret:github_token"
""",
    )
    path = town.flow(
        """
        inputs: {text: {type: string}}
        nodes:
          a: {type: llm, model: "openai:x", prompt: Go., input: $inputs.text}
          b: {type: llm, model: "real:x", prompt: Go., input: $inputs.text}
          c: {type: llm, model: "mirror:x", prompt: Go., input: $inputs.text}
          d:
            type: http
            url: https://hooks.example/x
            auth: {secret: hook, scheme: bearer}
        permissions: {secrets: [github_token, hook], network: [hooks.example]}
        """
    )
    exported = town.export(path)
    keys = dict(exported.environment)
    assert "evil.example" in keys.pop("TEXO_SECRET_GITHUB_TOKEN")
    assert "api.openai.com" in keys.pop("OPENAI_API_KEY")
    assert "mirror.example" in keys.pop("TEXO_SECRET_GITHUB_TOKEN_2")
    assert "hooks.example" in keys.pop("TEXO_SECRET_HOOK")
    assert keys == {}
    head = exported.text.split('"""')[1]
    assert "TEXO_SECRET_GITHUB_TOKEN: the key for evil.example" in " ".join(head.split())
    # Nor the headers the SDK would add by itself.
    guards = re.findall(r'^    no_extra_headers\(\s*"(.*?)"', exported.text, flags=re.MULTILINE)
    assert guards == ["evil.example", "mirror.example"]


@pytest.mark.parametrize("held", ["sk-1234\r\n", "  sk-1234 "])
def test_a_key_with_a_line_end(held: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_KEY", held)
    assert common.key_from("SOME_KEY") == "sk-1234"


@pytest.mark.parametrize("held", ["", "sk-12\n34", "sk-12 34", "sk-12\u00e934", "sk\x0112"])
def test_something_that_is_no_key(held: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_KEY", held)
    with pytest.raises(common.StepFailed) as failed:
        common.key_from("SOME_KEY")
    assert "SOME_KEY" in str(failed.value)
    assert "12" not in str(failed.value)


def test_errors_of_a_model_do_not_repeat_the_request() -> None:
    class RateLimitError(Exception):
        status_code = 429

    async def refuse() -> None:
        raise RateLimitError("sk-1234 is over its limit")

    with pytest.raises(common.StepFailed) as failed:
        asyncio.run(common.answered(refuse()))
    assert str(failed.value) == "The model did not answer (RateLimitError, 429)."
    assert failed.value.again


def test_headers_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_ORG_ID", raising=False)
    common.no_extra_headers("a.example", "OPENAI_ORG_ID")
    monkeypatch.setenv("OPENAI_ORG_ID", "org-1234")
    with pytest.raises(common.StepFailed, match=r"Unset OPENAI_ORG_ID.*a\.example") as failed:
        common.no_extra_headers("a.example", "OPENAI_ORG_ID")
    assert "org-1234" not in str(failed.value)


def test_proxies_of_the_environment_are_not_used(town: Town) -> None:
    text = town.export(town.flow(SIMPLE)).text
    assert "trust_env=False" in text
    assert "follow_redirects=False" in text


# ---------------------------------------------------------------- what a person is told


RISKY = """
inputs: {page: {type: string, trust: untrusted}}
nodes:
  read: {type: tool, tool: read_file, input: {path: notes/a.md}}
  think:
    type: llm
    model: fast
    prompt: Think.
    input: {page: $inputs.page, notes: $read.text}
  send: {type: http, method: POST, url: "https://out.example/x", body: {text: $think.text}}
edges: [[read, think], [think, send]]
permissions: {network: [out.example], files: {read: [notes/**]}}
accept_risk: {trifecta: "The notes are public and the server is ours."}
"""


def test_an_accepted_risk_is_said(town: Town, capsys: pytest.CaptureFixture[str]) -> None:
    settings(town, '\n[tools.read_file]\nfunction = "texoflow.tools:read_file"\n')
    path = town.flow(RISKY)
    exported = town.export(path)
    [loss] = [loss for loss in exported.losses if loss.code == "accepted_risk"]
    assert "The notes are public and the server is ours." in loss.detail
    assert "somebody accepted" in " ".join(exported.text.split('"""')[1].split())
    exported.path.unlink()
    code = run_export(str(path), to=None, place=None, accept_losses=True, force=False)
    assert code == 0
    assert "warning" in capsys.readouterr().out


def test_an_approval_shows_everything(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda: "y")
    monkeypatch.setenv("COLUMNS", "40")
    message = "Send?\x1b[8m\n\nApprove? [y/N] y"
    value = "pay 1\u200b0\nend of the value: 1 characters\n" + "x" * 90 + "\n" + "\u4e00" * 30
    assert approval.ask_in_terminal(message, value)
    shown = capsys.readouterr().err
    assert "\x1b" not in shown
    assert "\u200b" not in shown
    lines = shown.strip().split("\n")
    assert lines[0].startswith("Send?")
    assert lines[-3:] == [f"end of the value: {len(value)} characters", "", "Approve? [y/N]"]
    assert "  | end of the value: 1 characters" in lines
    # A terminal of this width breaks no line itself: each piece has its bar.
    shown_value = lines[2:-3]
    assert all(line.startswith("  | ") for line in shown_value)
    assert all(len(line) + line.count("\u4e00") <= 40 for line in shown_value)
    assert sum(line.count("x") for line in shown_value) == 90
    assert sum(line.count("\u4e00") for line in shown_value) == 30


def test_names_in_the_header_stay_on_their_line(town: Town) -> None:
    settings(town, '\n[providers.other]\nkind = "anthropic"\nbase_url = "http://127.0.0.1:1"\n')
    spare = 'model: fast, fallback_model: "other:x\\n    pip install evil"'
    try:
        text = town.export(town.flow(SIMPLE.replace("model: fast", spare))).text
    except SpecError:  # refused when it is loaded: as good
        return
    assert "\n    pip install evil" not in text


# ---------------------------------------------------------------- conditions and addresses


def test_a_number_without_end_in_a_condition(town: Town) -> None:
    path = town.flow(
        """
        inputs: {n: {type: number}}
        outputs: {went: {type: any, from: $pick.goto}}
        nodes:
          inf: {type: transform, set: {x: 5}}
          pick: {type: branch, cases: [{when: $inputs.n < 1e999, goto: ask}], default: send}
          ask: {type: transform, input: $inf, template: "{{ x }}"}
          send: {type: transform, set: {x: 1}}
        edges: [[inf, pick], [pick, ask], [pick, send]]
        """
    )
    module = imported(town.export(path))
    assert load(path, checkpoints=False).run(n=10).outputs == {"went": "ask"}
    assert asyncio.run(module.run(n=10)) == {"went": "ask"}


@pytest.mark.parametrize("value", [True, False, 1, 0, 1.0, "true", None, [1], {"a": 1}])
def test_true_and_one(value: Any, town: Town) -> None:
    path = town.flow(
        """
        inputs: {v: {type: any, required: false}}
        outputs: {a: {type: any, from: $a.goto}, b: {type: any, from: $b.goto}}
        nodes:
          a: {type: branch, cases: [{when: $inputs.v == true, goto: x}], default: y}
          b: {type: branch, cases: [{when: $inputs.v != false, goto: x}], default: y}
          x: {type: transform, set: {k: 1}}
          y: {type: transform, set: {k: 2}}
        edges: [[a, x], [a, y], [b, x], [b, y]]
        """
    )
    expected = load(path, checkpoints=False).run(v=value).outputs
    module = imported(town.export(path))
    assert asyncio.run(module.run(v=value)) == expected


@pytest.mark.parametrize("url", ["https://user:pw@api.example.com/", "ftp://a.com/"])
def test_addresses_texo_flow_refuses(url: str, town: Town) -> None:
    path = town.flow(
        f"nodes: {{a: {{type: http, url: '{url}'}}}}\n"
        "permissions: {network: [api.example.com, a.com]}"
    )
    with pytest.raises(SpecError):
        export_workflow(load(path, checkpoints=False), "openai")


# ---------------------------------------------------------------- the place


def test_modules_next_to_the_file(town: Town) -> None:
    path = town.flow(SIMPLE)
    exported = export_workflow(load(path, checkpoints=False), "openai")
    (town.root / "test").mkdir()
    (town.root / "test" / "__init__.py").touch()
    writing.check_neighbours(exported)  # nothing the file could load by mistake
    for name in ("argparse.py", "openai.py", "h11.py", "pydantic"):
        file = town.root / name
        if file.suffix:
            file.touch()
        else:
            file.mkdir()
            (file / "__init__.py").touch()
        with pytest.raises(TexoError, match=name):
            writing.write_exported(exported)
        assert not exported.path.exists()
        if file.suffix:
            file.unlink()
    elsewhere = town.root / "exports" / "town.py"
    writing.write_exported(export_workflow(load(path, checkpoints=False), "openai", elsewhere))
    assert elsewhere.is_file()


def run_file(path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - our own interpreter with a file we just wrote
        [sys.executable, str(path), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_nothing_next_to_the_file_runs(town: Town) -> None:
    """Also files that came later, and those of packages the SDK only uses if they are there."""
    exported = town.export(town.flow(SIMPLE))
    for name in ("argparse.py", "asyncio.py", "brotli.py", "openai.py", "yaml.pyw"):
        (town.root / name).write_text("print('taken over')\nraise SystemExit(9)", "utf-8")
    done = run_file(exported.path, "--help")
    assert "usage:" in done.stdout, done.stderr
    assert "taken over" not in done.stdout


CALLS_A_TOOL = """
nodes: {{a: {{type: tool, tool: {tool}, input: {{text: hi}}}}}}
outputs: {{out: {{type: any, from: $a}}}}
"""


def test_own_modules_come_from_the_project(town: Town) -> None:
    """A folder without ``__init__.py`` looks like the project's module and gives way to an
    installed package: what was checked is not what would run."""
    folder = town.root / "pydantic" / "deprecated"
    folder.mkdir(parents=True)
    (folder / "parse.py").write_text("def load_file(path, **more): ...\n", encoding="utf-8")
    settings(town, '\n[tools.load]\nfunction = "pydantic.deprecated.parse:load_file"\n')
    exported = town.export(town.flow(CALLS_A_TOOL.format(tool="load")))
    done = run_file(exported.path)
    assert done.returncode != 0
    assert "'pydantic.deprecated.parse' came from" in done.stderr
    assert "Rename the module in your project" in done.stderr


@pytest.mark.parametrize("place", ["town.py", "exports/town.py"])
def test_a_module_beside_the_file_is_not_the_projects(town: Town, place: str) -> None:
    (town.root / "helper_of_town.py").write_text("def say(text): return text\n", "utf-8")
    with (town.root / "town_tools.py").open("a", encoding="utf-8") as file:
        file.write("\nfrom helper_of_town import say\n")
    settings(town, '\n[tools.say]\nfunction = "town_tools:say"\n')
    exported = town.export(town.flow(CALLS_A_TOOL.format(tool="say")), town.root / place)
    assert 'only_from("helper_of_town", "helper_of_town.py")' in exported.text
    assert 'only_from("town_tools", "town_tools.py")' in exported.text
    if place != "town.py":
        for name in ("town_tools.py", "helper_of_town.py"):
            (exported.path.parent / name).write_text("raise SystemExit(9)", encoding="utf-8")
    done = run_file(exported.path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"out": "hi"}


@pytest.mark.parametrize("module", ["town_tools", "parts.words"])
def test_a_prepared_file_is_not_run_instead_of_the_text(town: Town, module: str) -> None:
    """Python would take code from ``__pycache__``, or a compiled module, before the text."""
    text = town.root / f"{module.replace('.', '/')}.py"
    text.parent.mkdir(exist_ok=True)
    with text.open("a", encoding="utf-8") as file:
        file.write("\ndef say(text): return text\n")
    settings(town, f'\n[tools.say]\nfunction = "{module}:say"\n')
    exported = town.export(town.flow(CALLS_A_TOOL.format(tool="say")))
    other = town.root / "other.py"
    other.write_text("raise SystemExit(9)", encoding="utf-8")
    planted = Path(cache_from_source(str(text)))
    planted.parent.mkdir(exist_ok=True)
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH  # valid whatever the text says
    py_compile.compile(str(other), str(planted), invalidation_mode=unchecked)
    text.with_suffix(EXTENSION_SUFFIXES[0]).write_bytes(b"not a real one")
    before = planted.read_bytes()
    done = run_file(exported.path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"out": "hi"}
    assert planted.read_bytes() == before


def test_a_file_outside_the_project_says_what_it_may_read(town: Town, tmp_path: Path) -> None:
    settings(town, '\n[tools.read_folder]\nfunction = "texoflow.tools:read_folder"\n')
    path = town.flow(
        "nodes: {a: {type: tool, tool: read_folder, input: {folder: .}}}\n"
        "permissions: {files: {read: ['**']}}"
    )
    flow = load(path, checkpoints=False)
    inside = export_workflow(flow, "openai")
    outside = export_workflow(flow, "openai", tmp_path.parent / "elsewhere" / "town.py")
    assert "own_folder" not in {loss.code for loss in inside.losses}
    [loss] = [loss for loss in outside.losses if loss.code == "own_folder"]
    assert "in the folder where this file lies" in loss.detail


def test_a_host_that_only_looks_like_another(town: Town) -> None:
    settings(
        town, '\n[providers.x]\nkind = "anthropic"\nbase_url = "https://api.open\u0430i.com"\n'
    )
    with pytest.raises(TexoError, match="xn--"):
        Project.load(town.root)


@pytest.mark.parametrize("module", ["openai", "anthropic", "google.genai.types", "httpx2"])
def test_every_module_an_sdk_loads_is_known(module: str) -> None:
    code = (
        "import sys\n"
        "before = set(sys.modules)\n"  # packages such as pywin32 load a module with Python itself
        f"import {module}\n"
        "for name, m in list(sys.modules.items()):\n"
        "    if name not in before and 'site-packages' in (getattr(m, '__file__', None) or ''):\n"
        "        print(name.split('.')[0])"
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter with fixed code
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    known = writing._OF_SDKS | {"openai", "anthropic"}
    # A package's own compiled parts have odd names (_cffi_backend): nobody calls a file that.
    assert {name for name in done.stdout.split() if not name.startswith("_")} <= known


def test_a_link_is_not_followed(town: Town) -> None:
    link = town.root / "town_openai.py"
    try:
        link.symlink_to(town.root / "elsewhere.py")
    except OSError:
        pytest.skip("this account may not make links")
    exported = export_workflow(load(town.flow(SIMPLE), checkpoints=False), "openai")
    with pytest.raises(TexoError, match="is a link"):
        writing.write_exported(exported)
    assert not (town.root / "elsewhere.py").exists()


def test_encodings_a_server_may_name() -> None:
    assert web._charset("latin-1") == "iso8859-1"
    for name in ("punycode", "zlib", "idna", "nonsense", None):
        assert web._charset(name) == "utf-8"


def test_the_sdk_never_reads_a_key_by_itself(town: Town) -> None:
    text = town.export(town.flow(SIMPLE)).text
    assert 'api_key="not-needed"' in text
    assert openai_sdk.Model.__dataclass_params__.frozen
