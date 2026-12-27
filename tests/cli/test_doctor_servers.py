"""``texo doctor`` asks the model servers on this computer, and nobody else.

A small imitated server stands in for Ollama; the real one is never needed.
"""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Callable, Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from tests.cli.conftest import Texo
from texoflow.cli import servers
from texoflow.cli.servers import ask as really_ask
from texoflow.cli.servers import full_name
from texoflow.security.secrets import set_secret

KEY = "lm-TESTONLY-0123456789abcdef"
Answer = tuple[int, dict[str, str], bytes]


class Imitation(ThreadingHTTPServer):
    """Answers with what a test put into ``answers``, by path, and keeps what it was asked."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.answers: dict[str, Answer] = {}
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.wait_s = 0.0

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.server_port}"

    def says(self, path: str, content: Any) -> None:
        self.answers[path] = (200, {}, json.dumps(content).encode())

    def is_ollama(self, *pulled: str, contexts: Mapping[str, Any] | None = None) -> None:
        self.says("/api/version", {"version": "0.14.0"})
        self.says("/api/tags", {"models": [{"name": name} for name in pulled]})
        loaded = [{"name": name, "context_length": n} for name, n in (contexts or {}).items()]
        self.says("/api/ps", {"models": loaded})


class _Handler(BaseHTTPRequestHandler):
    server: Imitation

    def do_GET(self) -> None:
        self.server.asked.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        time.sleep(self.server.wait_s)
        status, headers, body = self.server.answers.get(self.path, (404, {}, b"not here"))
        try:
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:  # the other side had enough
            self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - its name in http.server
        pass


@pytest.fixture
def start() -> Iterator[Callable[[], Imitation]]:
    running: list[Imitation] = []

    def begin() -> Imitation:
        server = Imitation()
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        running.append(server)
        return server

    yield begin
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.fixture
def server(start: Callable[[], Imitation]) -> Imitation:
    return start()


@pytest.fixture(autouse=True)
def ask(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real thing again (conftest replaces it), with patience for a computer that is busy."""
    monkeypatch.setattr(servers, "ask", really_ask)
    monkeypatch.setattr(servers, "TIME_LIMIT_S", 30.0)


@pytest.fixture
def closed() -> Iterator[str]:
    """An address of this computer where nothing answers, and nothing else can start to."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        yield f"127.0.0.1:{held.getsockname()[1]}"


def project(
    folder: Path, address: str, *, model: str = "llama3.2", used: bool = True, more: str = ""
) -> None:
    (folder / "texo.toml").write_text(
        f'[providers.mine]\nkind = "openai_compat"\nbase_url = "http://{address}/v1"\n{more}\n'
        f'[models]\nfast = "mine:{model}"\n',
        encoding="utf-8",
    )
    (folder / ".gitignore").write_text(".texo/\n", encoding="utf-8")
    (folder / "workflows").mkdir(exist_ok=True)
    step = "{type: llm, model: fast, prompt: Hi.}" if used else "{type: transform, template: Hi.}"
    (folder / "workflows" / "w.flow.yaml").write_text(
        f"version: 1\nname: w\nnodes: {{a: {step}}}\n", encoding="utf-8"
    )


def said(texo: Texo, *, code: int = 0) -> str:
    result = texo("doctor")
    assert result.stderr == ""
    assert result.exit_code == code, result.stdout
    return result.stdout


def test_ollama_with_the_model_is_fine(texo: Texo, workdir: Path, server: Imitation) -> None:
    server.is_ollama("llama3.2:latest", "other:7b")
    project(workdir, server.address)
    text = said(texo)
    assert f"ok  provider 'mine': Ollama is running at {server.address}" in text
    assert "ok  llama3.2 is pulled" in text
    assert "other" not in text  # not this project's


def test_a_model_that_is_not_pulled(texo: Texo, workdir: Path, server: Imitation) -> None:
    server.is_ollama("llama3.2:1b")
    project(workdir, server.address)
    text = said(texo, code=1)
    assert "missing  llama3.2 is not pulled. Fix: ollama pull llama3.2\n" in text
    assert "1 problem found" in text

    project(workdir, server.address, used=False)
    assert "note  llama3.2 is not pulled. Fix: ollama pull llama3.2 (no" in said(texo)


def test_a_model_that_only_an_agent_uses_counts(
    texo: Texo, workdir: Path, server: Imitation
) -> None:
    server.is_ollama()
    project(workdir, server.address, used=False)
    (workdir / "agents").mkdir()
    (workdir / "agents" / "a.agent.yaml").write_text(
        'version: 1\nid: a\nname: A\ndescription: d\ntask: t\nmodel: "mine:qwen3:8b"\n',
        encoding="utf-8",
    )
    assert "missing  qwen3:8b is not pulled. Fix: ollama pull qwen3:8b" in said(texo, code=1)


def test_a_model_inside_a_loop_counts(texo: Texo, workdir: Path, server: Imitation) -> None:
    server.is_ollama()
    project(workdir, server.address, used=False)
    (workdir / "workflows" / "w.flow.yaml").write_text(
        "version: 1\nname: w\nnodes:\n  a:\n    type: loop\n    max_rounds: 2\n"
        "    nodes: {b: {type: llm, model: fast, prompt: Hi.}}\n",
        encoding="utf-8",
    )
    assert "missing  llama3.2 is not pulled" in said(texo, code=1)


def test_the_context_of_a_loaded_model(texo: Texo, workdir: Path, server: Imitation) -> None:
    project(workdir, server.address)
    server.is_ollama("llama3.2:latest", contexts={"llama3.2:latest": 32_768})
    text = said(texo)
    assert "ok  llama3.2 is loaded, with a context of 32,768 tokens" in text
    assert "OLLAMA_CONTEXT_LENGTH" not in text

    server.is_ollama("llama3.2:latest", contexts={"llama3.2:latest": 4_096})
    text = said(texo)  # worth knowing, but nothing is broken
    assert "note  llama3.2 is loaded with a context of only 4,096 tokens" in text
    assert "without an error" in text
    assert "OLLAMA_CONTEXT_LENGTH" in text


def test_a_server_that_is_not_running(texo: Texo, workdir: Path, closed: str) -> None:
    project(workdir, closed)
    text = said(texo, code=1)
    assert f"problem  provider 'mine': no model server answers at {closed}" in text
    assert "ollama serve" in text

    project(workdir, closed, used=False)
    text = said(texo)
    assert f"note  provider 'mine': no model server answers at {closed}" in text
    assert "ok  everything looks right" in text


def test_another_kind_of_server_is_not_asked_for_models(
    texo: Texo, workdir: Path, server: Imitation
) -> None:
    project(workdir, server.address)
    assert f"ok  provider 'mine': a server answers at {server.address}" in said(texo)
    assert [path for path, _ in server.asked] == ["/api/version"]


def test_localhost_is_found_wherever_it_listens(
    texo: Texo, workdir: Path, server: Imitation, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def both(host: str, port: int) -> list[str]:
        return ["::1", "127.0.0.1"]  # the usual order on Windows; Ollama is at the second only

    monkeypatch.setattr(servers, "system_resolver", both)
    server.is_ollama("llama3.2:latest")
    project(workdir, f"localhost:{server.server_port}")
    assert "Ollama is running at localhost" in said(texo)


# ------------------------------------------------------------- what must not happen


def test_no_key_is_sent_or_shown(texo: Texo, workdir: Path, server: Imitation) -> None:
    server.is_ollama("llama3.2:latest")
    set_secret("mine", KEY)
    project(workdir, server.address, used=False, more='api_key = "secret:mine"')
    assert KEY not in said(texo)
    assert len(server.asked) == 3
    for path, headers in server.asked:
        assert KEY not in path + json.dumps(headers)
        assert not {"authorization", "cookie", "x-api-key"} & set(headers)


def test_a_redirect_is_not_followed(
    texo: Texo, workdir: Path, start: Callable[[], Imitation]
) -> None:
    first, second = start(), start()
    first.answers["/api/version"] = (302, {"Location": f"http://{second.address}/"}, b"")
    project(workdir, first.address)
    assert "a server answers" in said(texo)
    assert second.asked == []


def test_a_proxy_in_the_environment_is_not_used(
    texo: Texo, workdir: Path, start: Callable[[], Imitation], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, proxy = start(), start()
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://{proxy.address}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    server.is_ollama("llama3.2:latest")
    project(workdir, server.address)
    assert "Ollama is running" in said(texo)
    assert proxy.asked == []


@pytest.mark.parametrize("address", ["models.example.com", "192.168.1.20:11434", "0.0.0.0:11434"])
def test_another_computer_is_never_asked(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    def refuse(*args: object, **options: object) -> None:
        raise AssertionError("asked")

    monkeypatch.setattr(servers, "fetch", refuse)
    project(workdir, address)
    assert "provider 'mine'" not in said(texo)


def test_localhost_that_means_another_computer(
    texo: Texo, workdir: Path, server: Imitation, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def elsewhere(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    def refuse(*args: object, **options: object) -> None:
        raise AssertionError("sent")

    monkeypatch.setattr(servers, "system_resolver", elsewhere)
    monkeypatch.setattr("texoflow.security.net._send", refuse)
    project(workdir, f"localhost:{server.server_port}")
    result = texo("doctor")
    assert result.exit_code == 1
    assert "no model server answers at localhost" in result.stdout


@pytest.mark.parametrize(
    "answer",
    [
        (200, {}, b"x" * 3_000_000),
        (200, {"Content-Encoding": "br"}, b"x"),
        (200, {}, b"[" * 100_000),
        (200, {}, b'{"version": 5}'),
        (500, {}, b'{"version": "1"}'),
    ],
    ids=["huge", "packed", "deep", "odd", "broken"],
)
def test_an_odd_answer_is_only_an_answer(
    texo: Texo, workdir: Path, server: Imitation, answer: Answer
) -> None:
    server.answers["/api/version"] = answer
    project(workdir, server.address)
    assert "a server answers" in said(texo)


def test_odd_lists_of_models(texo: Texo, workdir: Path, server: Imitation) -> None:
    project(workdir, server.address)
    server.is_ollama()
    server.says("/api/tags", {"models": [None, 5, {"name": 7}, {"name": "llama3.2"}]})
    server.says("/api/ps", {"models": [{"name": "llama3.2", "context_length": "4096"}]})
    assert "ok  llama3.2 is pulled" in said(texo)
    server.says("/api/tags", {"error": "\x1b[2Jbusy"})
    text = said(texo)
    assert "note  Ollama did not say which models it has" in text
    assert "busy" not in text


def test_a_slow_server_does_not_hold_doctor_up(
    texo: Texo, workdir: Path, server: Imitation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(servers, "TIME_LIMIT_S", 0.2)
    server.wait_s = 1.0
    project(workdir, server.address)
    assert "no model server answers" in said(texo, code=1)


def test_a_port_that_cannot_be(texo: Texo, workdir: Path) -> None:
    project(workdir, "127.0.0.1:99999")
    assert "no model server answers at 127.0.0.1:99999" in said(texo, code=1)


def test_a_name_that_a_shell_could_read_is_not_put_in_a_command(
    texo: Texo, workdir: Path, server: Imitation
) -> None:
    server.is_ollama()
    project(workdir, server.address, model="x;calc")
    assert "Fix: ollama pull <model>" in said(texo, code=1)


@pytest.mark.parametrize(
    ("written", "listed"),
    [
        ("llama3.2", "llama3.2:latest"),
        ("Qwen3:8B", "qwen3:8b"),
        ("hf.co/Someone/Model-GGUF", "hf.co/someone/model-gguf:latest"),
        ("registry.ollama.ai/library/llama3.2", "llama3.2:latest"),
        ("localhost:5000/me/model", "localhost:5000/me/model:latest"),
    ],
)
def test_names_as_ollama_lists_them(written: str, listed: str) -> None:
    assert full_name(written) == listed
