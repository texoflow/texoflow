"""What people download: the wheel and the source package hold what they need and nothing else."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from texoflow.security.redact import key_matches
from texoflow.studio.server import static_folder

REPO = Path(__file__).parents[2]
UNWANTED = re.compile(r"(^|/)(tests|frontend|docs|node_modules|\.texo|\.env[^/]*|__pycache__)(/|$)")


@pytest.fixture(scope="module")
def packages(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not (static_folder() / "index.html").is_file():
        pytest.skip("the frontend is not built: cd frontend && npm ci && npm run build")
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        pytest.skip("needs uv: run the tests with 'uv run python -m pytest'")
    out = tmp_path_factory.mktemp("dist")
    for command in (
        [uv, "build", "--quiet", "--out-dir", str(out)],
        [sys.executable, "-m", "twine", "check", "--strict", *("*.whl", "*.tar.gz")],
    ):
        done = subprocess.run(  # noqa: S603 - fixed commands, no shell
            [
                str(p)
                for part in command
                for p in (sorted(out.glob(part)) if "*" in part else [part])
            ],
            cwd=REPO,
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"},
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    return out


def test_the_wheel(packages: Path) -> None:
    (path,) = packages.glob("*.whl")
    with zipfile.ZipFile(path) as wheel:
        names = wheel.namelist()
        texts = [n for n in names if n.endswith((".py", ".toml", ".yaml", ".json", ".md", ".txt"))]
        assert [n for n in texts if key_matches(wheel.read(n).decode("utf-8"))] == []
        metadata = wheel.read(next(n for n in names if n.endswith("/METADATA"))).decode("utf-8")
    assert [n for n in names if UNWANTED.search(n)] == []
    static = "texoflow/studio/static/"
    assert {f"{static}index.html", "texoflow/py.typed"} <= set(names)
    assert sum(n.startswith(static) and n.endswith(".woff2") for n in names) == 4
    licences = {n.rsplit("/", 1)[-1] for n in names if "/licenses/" in n}
    assert licences == {"LICENSE", "Geist-OFL.txt", "third-party.md"}
    assert "License-Expression: Apache-2.0" in metadata
    assert "Requires-Python: >=3.11" in metadata


def test_the_source_package(packages: Path) -> None:
    (path,) = packages.glob("*.tar.gz")
    with tarfile.open(path) as source:
        names = [n.partition("/")[2] for n in source.getnames()]
    assert [n for n in names if UNWANTED.search(n)] == []
    outside = {n for n in names if n and not n.startswith("src")}
    assert outside == {
        "README.md", "LICENSE", "CHANGELOG.md", "pyproject.toml", ".gitignore", "PKG-INFO",
    }  # fmt: skip
    # It builds without Node.js, so the finished Studio is in it.
    assert "src/texoflow/studio/static/index.html" in names
