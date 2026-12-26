"""A server on this computer that plays the model, and a way to run a workflow twice.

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

from texoflow import load
from texoflow.export.file import Exported, export_workflow

Body = dict[str, Any]
Rule = Callable[[Body], "dict[str, Any] | None"]


def made_up(schema: dict[str, Any], seed: str) -> Any:
    """A value that fits a JSON schema, always the same one for the same seed."""
    number = int(hashlib.sha256(seed.encode()).hexdigest()[:6], 16)
    if "enum" in schema:
        return schema["enum"][number % len(schema["enum"])]
    kind = schema.get("type", "string")
    if kind == "object":
        properties = schema.get("properties", {})
        return {name: made_up(inner, f"{seed}.{name}") for name, inner in properties.items()}
    if kind == "array":
        items = schema.get("items", {"type": "string"})
        return [made_up(items, f"{seed}.{index}") for index in range(2 + number % 2)]
    values = {"boolean": number % 2 == 0, "integer": number % 90, "number": number % 90 + 0.5}
    return values.get(kind, f"text {number:x}")


def answer(content: Any = None, calls: list[tuple[str, Any]] | None = None) -> dict[str, Any]:
    """A model's answer: text (or JSON), or functions to call."""
    message: dict[str, Any] = {"role": "assistant", "content": None}
    if content is not None:
        message["content"] = content if isinstance(content, str) else json.dumps(content)
    if calls:
        message["tool_calls"] = [
            {
                "id": f"call_{index}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": given if isinstance(given, str) else json.dumps(given),
                },
            }
            for index, (name, given) in enumerate(calls)
        ]
    return message


@dataclass
class ModelServer:
    """Answers Chat Completions. ``rules`` are asked first; the rest is made up."""

    url: str = ""
    requests: list[Body] = field(default_factory=list)
    keys: list[str | None] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    status: Callable[[Body], int] = lambda _: 200
    """The status code for a request: anything but 200 is a failure."""

    def reply(self, body: Body) -> dict[str, Any]:
        for rule in self.rules:
            if (found := rule(body)) is not None:
                return found
        seed = json.dumps(body, sort_keys=True)
        used = any(message["role"] == "tool" for message in body["messages"])
        if body.get("tools") and not used:
            return answer(
                calls=[
                    (tool["function"]["name"], made_up(tool["function"]["parameters"], seed))
                    for tool in body["tools"]
                ]
            )
        if "response_format" in body:
            schema = body["response_format"]["json_schema"]["schema"]
            return answer(made_up(schema, seed))
        return answer(f"An answer, {hashlib.sha256(seed.encode()).hexdigest()[:8]}.")

    def take(self) -> list[Body]:
        """The requests since the last time. Steps run side by side, so in a fixed order."""
        found, self.requests = self.requests, []
        return sorted(found, key=lambda body: json.dumps(body, sort_keys=True))


@pytest.fixture
def server() -> Iterator[ModelServer]:
    """The model server, on a free port of this computer."""
    model = ModelServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model.requests.append(body)
            model.keys.append(self.headers["Authorization"])
            if (status := model.status(body)) != 200:
                return self.send(status, {"error": {"message": "no"}})
            message = model.reply(body)
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            usage = {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
            return self.send(
                200,
                {
                    "id": "c", "object": "chat.completion", "created": 0, "model": body["model"],
                    "choices": [choice], "usage": usage,
                },
            )  # fmt: skip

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
    model.url = f"http://127.0.0.1:{httpd.server_port}/v1"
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
kind = "openai_compat"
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

    def flow(self, text: str, name: str = "town") -> Path:
        body = textwrap.dedent(text).strip()
        path = self.root / "workflows" / f"{name}.flow.yaml"
        path.write_text(f"version: 1\nname: {name}\n{body}\n", encoding="utf-8")
        return path

    def export(self, path: Path, place: Path | None = None) -> Exported:
        """The exported file, written to disk."""
        exported = export_workflow(load(path, checkpoints=False), "openai", place)
        exported.path.parent.mkdir(parents=True, exist_ok=True)
        exported.path.write_text(exported.text, encoding="utf-8", newline="\n")
        return exported


@pytest.fixture
def town(tmp_path: Path, server: ModelServer) -> Iterator[Town]:
    for folder in ("agents", "workflows", "prompts"):
        (tmp_path / folder).mkdir()
    (tmp_path / "texo.toml").write_text(SETTINGS.format(url=server.url), encoding="utf-8")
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
