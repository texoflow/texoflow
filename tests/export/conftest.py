"""A server on this computer that plays the models of one SDK, and a way to run a workflow twice.

``both`` runs a workflow in Texo Flow and as an exported file against the same server. The
server's answers are worked out from the request alone, so any difference between two requests
also leads to different answers.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import json
import re
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.export.protocols import PROTOCOLS, Answer, Asked, Body, Protocol, answer, made_up
from texoflow import load
from texoflow.export.file import Exported, export_workflow
from texoflow.export.targets import TARGETS

Rule = Callable[[Asked], "Answer | None"]


@dataclass
class ModelServer:
    """Answers one SDK's requests. ``rules`` are asked first; the rest is made up."""

    protocol: Protocol
    url: str = ""
    requests: list[Body] = field(default_factory=list)
    keys: list[str | None] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    status: Callable[[Asked], int] = lambda _: 200
    """The status code for a request: anything but 200 is a failure."""

    def reply(self, asked: Asked, body: Body) -> Answer:
        for rule in self.rules:
            if (found := rule(asked)) is not None:
                return found
        seed = json.dumps(body, sort_keys=True)
        if asked.tools and not asked.used:
            return answer(
                calls=[(name, made_up(takes, seed)) for name, takes in asked.tools.items()]
            )
        if asked.schema is not None:
            return answer(made_up(asked.schema, seed))
        return self.in_words(asked, seed)

    def in_words(self, asked: Asked, seed: str) -> Answer:
        """An answer to a request that only says in words which form it wants."""
        if '"agent": "<agent id>"' in asked.system:
            agents = re.findall(r"^- (\w+): ", asked.system, re.MULTILINE)
            return answer({"agent": agents[len(seed) % len(agents)]})
        if match := re.search(r"JSON object with the fields: (.+)\.", asked.system):
            fields = {name: self.fields[name] for name in match[1].split(", ")}
            return answer(made_up({"type": "object", "properties": fields}, seed))
        return answer(f"An answer, {hashlib.sha256(seed.encode()).hexdigest()[:8]}.")

    fields: dict[str, Body] = field(default_factory=dict)
    """The form of an agent's answer, for SDKs that cannot send it along with tools."""

    def take(self) -> list[Body]:
        """The requests since the last time. Steps run side by side, so in a fixed order."""
        found, self.requests = self.requests, []
        return sorted(found, key=lambda body: json.dumps(body, sort_keys=True))


SDKS = list(TARGETS)


@pytest.fixture(params=SDKS)
def sdk(request: pytest.FixtureRequest) -> str:
    """The SDK that a test exports for: every test that uses it runs once for each."""
    return str(request.param)


@pytest.fixture
def server(sdk: str) -> Iterator[ModelServer]:
    """The model server, on a free port of this computer."""
    model = ModelServer(PROTOCOLS[sdk])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked = model.protocol.asked(self.path.partition("?")[0], body)
            model.requests.append({"path": self.path, **body})
            model.keys.append(self.headers[model.protocol.key_header])
            if (status := model.status(asked)) != 200:
                return self.send(status, {"error": {"message": "no", "code": status}})
            return self.send(200, model.protocol.written(model.reply(asked, body)))

        def send(self, status: int, data: Any) -> None:
            content = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    model.url = f"http://127.0.0.1:{httpd.server_port}{model.protocol.path}"
    try:
        yield model
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


TOOLS = '''
"""Functions of the project that is exported."""

import asyncio


def shout(text, times=1):
    return {"text": text.upper() * times}


async def lookup(city):
    await asyncio.sleep(0)
    return {"city": city, "facts": (f"{city} is a city", "it is old")}


def broken(text):
    raise ValueError("sk-secret-detail " + text)


def numbers():
    return [3, 1, 2]
'''
SETTINGS = """
[project]
name = "exported"

[providers.local]
kind = "{kind}"
base_url = "{url}"

[models]
fast = "local:small"
smart = "local:large"

[tools.shout]
function = "town_tools:shout"
description = "Say it louder."
input_schema = {{ text = {{ type = "string" }}, times = {{ type = "integer", required = false }} }}
output_schema = {{ text = {{ type = "string" }}, note = {{ type = "string", default = "none" }} }}

[tools.lookup]
function = "town_tools:lookup"
description = "Facts about a city."
output_trust = "untrusted"
input_schema = {{ city = {{ type = "string" }} }}

[tools.broken]
function = "town_tools:broken"
input_schema = {{ text = {{ type = "string" }} }}

[tools.numbers]
function = "town_tools:numbers"
"""


AGENTS = {
    "helper": """
        name: Helper
        description: Knows cities.
        task: Tell what you know.
        model: smart
        tools: [lookup]
        input_schema: {city: {type: string}}
        output_schema: {facts: {type: array, items: {type: string}}}
    """,
    "lead": """
        name: Lead
        description: Plans trips.
        task: Plan the trip.
        instructions: |
          Be brief.

          Ask "Helper" about cities. {no} braces
        model: fast
        tools: [shout, broken, numbers]
        delegates: [helper, friend]
        limits: {max_steps: 6}
        output_schema: {plan: {type: string}}
    """,
    "friend": """
        name: Friend
        description: Chats.
        task: Chat.
        model: fast
    """,
}


@dataclass
class Town:
    """A small project whose models all live on the test's server."""

    root: Path
    server: ModelServer

    def agent(self, agent_id: str, text: str) -> None:
        body = textwrap.dedent(text).strip()
        path = self.root / "agents" / f"{agent_id}.agent.yaml"
        path.write_text(f"version: 1\nid: {agent_id}\n{body}\n", encoding="utf-8")

    def settings(self, text: str) -> None:
        """More lines for ``texo.toml``."""
        with (self.root / "texo.toml").open("a", encoding="utf-8") as file:
            file.write(textwrap.dedent(text))

    def flow(self, text: str, name: str = "town") -> Path:
        body = textwrap.dedent(text).strip()
        path = self.root / "workflows" / f"{name}.flow.yaml"
        path.write_text(f"version: 1\nname: {name}\n{body}\n", encoding="utf-8")
        return path

    def export(self, path: Path, place: Path | None = None) -> Exported:
        """The exported file, written to disk."""
        exported = export_workflow(
            load(path, checkpoints=False), self.server.protocol.target, place
        )
        exported.path.parent.mkdir(parents=True, exist_ok=True)
        exported.path.write_text(exported.text, encoding="utf-8", newline="\n")
        return exported


@pytest.fixture
def town(tmp_path: Path, server: ModelServer) -> Iterator[Town]:
    for folder in ("agents", "workflows", "prompts"):
        (tmp_path / folder).mkdir()
    (tmp_path / "texo.toml").write_text(
        SETTINGS.format(url=server.url, kind=server.protocol.kind), encoding="utf-8"
    )
    (tmp_path / "town_tools.py").write_text(TOOLS, encoding="utf-8")
    before = list(sys.path)
    yield Town(tmp_path, server)
    sys.path[:] = before
    sys.modules.pop("town_tools", None)


def imported(exported: Exported) -> ModuleType:
    """The exported file as a module. It must not know Texo Flow."""
    for node in ast.walk(ast.parse(exported.text)):
        modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
        assert not any(module.startswith("texoflow") for module in modules)
    name = f"exported_{hashlib.sha256(str(exported.path).encode()).hexdigest()[:8]}"
    spec = importlib.util.spec_from_file_location(name, exported.path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    folder = str(exported.path.parent)
    if folder not in sys.path:
        sys.path.append(folder)
    spec.loader.exec_module(module)
    return module


@dataclass
class Twice:
    """One workflow, run both ways."""

    outputs: dict[str, Any]
    requests: list[Body]
    text: str
    module: ModuleType


Both = Callable[..., Twice]


@pytest.fixture
def both(town: Town) -> Both:
    """Run a workflow in Texo Flow and as a file; both must ask and answer the same."""

    def run(path: Path, *, approve: bool | None = None, **inputs: Any) -> Twice:
        options = {} if approve is None else {"approve": lambda _: approve}
        result = load(path, checkpoints=False).run(inputs, **options)
        assert result.status == "completed", result.error
        asked = town.server.take()
        exported = town.export(path)
        module = imported(exported)
        given = dict(inputs) if approve is None else {**inputs, "approver": lambda *_: approve}
        outputs = asyncio.run(module.run(**given))
        assert town.server.take() == asked
        assert outputs == result.outputs
        return Twice(outputs, asked, exported.text, module)

    return run


@pytest.fixture
def both_fail(town: Town) -> Callable[..., tuple[str, str]]:
    """The same for a run that has to fail: the two messages, after the same requests."""

    def run(path: Path, **inputs: Any) -> tuple[str, str]:
        result = load(path, checkpoints=False).run(inputs)
        assert result.status == "failed"
        asked = town.server.take()
        module = imported(town.export(path))
        with pytest.raises(module.StepFailed) as failure:
            asyncio.run(module.run(**inputs))
        assert town.server.take() == asked
        return str(result.error), str(failure.value)

    return run
