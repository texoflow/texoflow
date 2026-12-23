"""The Phase 9 exit check (PLAN Q-3): what a new user does, with the package they would install.

The wheel is built and installed in a new environment, and every step goes through its ``texo``
command or the browser. The model is a stand-in for Ollama on this computer, so the provider
adapter and its HTTP calls are the real ones too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import Open, join, step
from texoflow.spec.yamlio import load_flow

REPO = Path(__file__).parents[2]
WINDOWS = sys.platform == "win32"
SCRIPTS = "Scripts" if WINDOWS else "bin"
EXE = ".exe" if WINDOWS else ""


def clean_env() -> dict[str, str]:
    """This shell's environment without anything that points back at the source tree."""
    dropped = ("PYTHON", "VIRTUAL_ENV", "UV_", "TEXO_", "COV_", "COVERAGE")
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(dropped)}


def sh(*command: str | Path, cwd: Path, expected: int = 0) -> str:
    done = subprocess.run(  # noqa: S603 - fixed commands, no shell
        [str(part) for part in command],
        cwd=cwd,
        env=clean_env(),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    output = done.stdout + done.stderr
    assert done.returncode == expected, f"{command} exited with {done.returncode}:\n{output}"
    return output


@pytest.fixture(scope="module")
def texo(browser: Browser, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The ``texo`` command of a freshly installed wheel, with the locked dependencies."""
    # ``browser`` comes first: it skips when the frontend, which the wheel must hold, is not built.
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        pytest.skip("needs uv: run the tests with 'uv run python -m pytest'")
    place = tmp_path_factory.mktemp("install")
    python = place / "venv" / SCRIPTS / f"python{EXE}"
    locked = place / "locked.txt"
    extras = ("--extra", "studio", "--extra", "openai")
    chosen = ("--frozen", "--no-dev", "--no-emit-project", *extras)

    def environment() -> None:
        sh(uv, "export", "--quiet", *chosen, "-o", locked, cwd=REPO)
        sh(uv, "venv", "--python", sys.executable, place / "venv", cwd=place)
        sh(uv, "pip", "install", "--python", python, "-r", locked, cwd=place)

    with ThreadPoolExecutor() as pool:  # neither needs the other
        ready = pool.submit(environment)
        sh(uv, "build", "--wheel", "--out-dir", place / "dist", cwd=REPO)
        ready.result()
    (wheel,) = (place / "dist").glob("texoflow-*.whl")
    sh(uv, "pip", "install", "--python", python, "--no-deps", wheel, cwd=place)
    sh(uv, "pip", "check", "--python", python, cwd=place)  # the wheel declares what it needs
    where = sh(python, "-c", "import texoflow; print(texoflow.__file__)", cwd=place)
    assert Path(where.strip()).is_relative_to(place / "venv")  # not the source tree
    return place / "venv" / SCRIPTS / f"texo{EXE}"


class Ollama:
    """Answers ``/v1/chat/completions`` like Ollama does, and keeps what it was sent."""

    def __init__(self) -> None:
        self.answer = ""
        self.asked: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                size = int(self.headers["Content-Length"])
                body = json.loads(self.rfile.read(size))
                outer.asked.append({"path": self.path, **body})
                answer = json.dumps(outer.completion(body["model"])).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - its signature
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def completion(self, model: str) -> dict[str, Any]:
        message = {"role": "assistant", "content": self.answer}
        return {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
        }


@pytest.fixture
def ollama() -> Iterator[Ollama]:
    model = Ollama()
    thread = threading.Thread(target=model.server.serve_forever)
    thread.start()
    yield model
    model.server.shutdown()
    model.server.server_close()
    thread.join(10)


@contextmanager
def studio(texo: Path, project: Path) -> Iterator[str]:
    """``texo studio`` in a terminal of its own; yields the address it prints."""
    process = subprocess.Popen(  # noqa: S603 - fixed command, no shell
        [str(texo), "studio", "--no-open"],
        cwd=project,
        env=clean_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0,
    )
    assert process.stdout is not None
    lines: Queue[str] = Queue()
    printed: list[str] = []
    reader = threading.Thread(target=lambda: [lines.put(line) for line in process.stdout or ()])
    reader.start()
    try:
        address = None
        while address is None:
            try:
                printed.append(lines.get(timeout=30))
            except Empty:
                raise AssertionError(f"texo studio printed no address: {printed}") from None
            address = re.search(r"http://127\.0\.0\.1:\d+/s/[\w-]+", printed[-1])
        yield address.group()
    finally:
        # Ctrl+C can not be sent to one process on Windows; Ctrl+Break takes the same path.
        process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        finally:
            reader.join(10)
            process.stdout.close()


def set_up(texo: Path, folder: Path, model_url: str) -> Path:
    """A new project whose models answer at ``model_url``. The demo works before any model does."""
    sh(texo, "init", "corner-shop", cwd=folder)
    project = folder / "corner-shop"
    sh(texo, "run", "--demo", "hello", cwd=project)
    config = project / "texo.toml"
    text = config.read_text("utf-8")
    assert "http://127.0.0.1:11434/v1" in text
    config.write_text(text.replace("http://127.0.0.1:11434/v1", model_url), "utf-8")
    return project


def build_workflow(page: Page) -> None:
    """Create an agent, put it in a new workflow before an approval step, and save."""
    library = page.get_by_label("Library")
    library.get_by_role("button", name="New agent").click()
    form = page.get_by_role("form", name="New agent")
    form.get_by_label("Name", exact=True).fill("Fact checker")
    form.get_by_label("Description", exact=True).fill("Checks claims against their sources.")
    form.get_by_label("Task", exact=True).fill("List every claim and say whether it holds.")
    form.get_by_role("button", name="Create agent").click()
    entry = library.get_by_role("button", name=re.compile("^Fact checker"))
    expect(entry).to_be_visible()

    page.get_by_role("banner").get_by_role("button", name="New workflow").click()
    page.get_by_label("Workflow name").fill("fact_check")
    page.get_by_role("button", name="Create workflow").click()
    expect(step(page, "Start")).to_be_visible()
    canvas = page.get_by_role("region", name="Canvas")
    entry.drag_to(canvas, target_position={"x": 520, "y": 260})
    expect(step(page, "Fact checker")).to_be_visible()
    page.get_by_role("tab", name="Steps").click()
    library.get_by_role("button", name="Add approval step").click()
    expect(step(page, "Approval")).to_be_visible()
    join(page, "start", "fact_checker")
    join(page, "fact_checker", "approval")
    expect(page.get_by_label("Thread from Fact checker to Approval")).to_have_count(1)
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()


def run_and_approve(page: Page, ollama: Ollama) -> None:
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    asked = page.get_by_role("group", name="Approval: Approval")
    # The first run in a new environment also compiles the provider's SDK, which takes a while.
    expect(asked).to_contain_text(ollama.answer, timeout=60_000)
    asked.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    (call,) = ollama.asked
    assert (call["path"], call["model"]) == ("/v1/chat/completions", "llama3.2")
    assert "List every claim" in json.dumps(call["messages"])


def edit_by_hand_and_back(page: Page, path: Path) -> None:
    """A hand edit shows on the canvas without a reload; a canvas edit keeps its comment."""
    message = load_flow(path).model.nodes["approval"].message
    text = path.read_text("utf-8")
    assert message in text
    by_hand = text.replace(message, "Is every claim checked?")
    path.write_text("# Reviewed by the shop owner.\n" + by_hand, "utf-8")
    expect(step(page, "Approval")).to_contain_text("Is every claim checked?")

    step(page, "Approval").click()
    settings = page.get_by_role("complementary", name="Inspector")
    settings.get_by_label("Message", exact=True).fill("Send the checked list?")
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    saved = path.read_text("utf-8")
    assert saved.startswith("# Reviewed by the shop owner.\n")
    assert "Send the checked list?" in saved


def test_from_install_to_a_workflow_edited_by_hand(
    texo: Path, ollama: Ollama, open_studio: Open, tmp_path: Path
) -> None:
    ollama.answer = "All three claims hold."
    project = set_up(texo, tmp_path, ollama.url)
    with studio(texo, project) as address:
        page = open_studio.visit(address + "/")
        build_workflow(page)
        run_and_approve(page, ollama)
        edit_by_hand_and_back(page, project / "workflows" / "fact_check.flow.yaml")
        page.close()  # before the Studio stops, or the page would report the lost connection

    # The same file from the terminal: it pauses, shows what it asks, and goes on when told to.
    sh(texo, "lint", cwd=project)
    paused = sh(texo, "run", "fact_check", cwd=project, expected=3)
    assert "Send the checked list?" in paused
    assert "All three claims hold." in paused
    shown = re.search(r"texo run fact_check (--resume \S+ --approve --seal \S+)", paused)
    assert shown is not None, paused
    sh(texo, "run", "fact_check", *shown.group(1).split(), cwd=project)
    assert len(ollama.asked) == 2  # one call each: resuming did not ask the model again
