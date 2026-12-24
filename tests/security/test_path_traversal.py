"""File access never leaves the project, and secrets and run history are never reachable."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import FlowFactory
from texoflow.errors import PermissionDenied
from texoflow.project import Project
from texoflow.security.permissions import Grant
from texoflow.spec.common import Permissions

EVERYTHING = Grant.of(Permissions.model_validate({"files": {"write": ["**"]}}))


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    root = tmp_path / "project"
    (root / "data").mkdir(parents=True)
    (root / "texo.toml").write_text("", encoding="utf-8")
    (root / "data" / "ok.md").write_text("fine", encoding="utf-8")
    (root / ".env").write_text("OPENAI_API_KEY=sk-not-real", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]", encoding="utf-8")
    (root / ".texo").mkdir()
    (root / ".texo" / "runs.db").write_text("", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    return Project.load(root)


def test_a_normal_path_is_allowed(proj: Project) -> None:
    real = EVERYTHING.check_file(proj, "data/ok.md", "read", node=None)
    assert real == (proj.root / "data" / "ok.md").resolve()


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "data/../../outside.txt",
        "data/./../../outside.txt",
        "..\\outside.txt",
        "data\\..\\..\\outside.txt",
        "/etc/passwd",
        "\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "C:outside.txt",
        "\\\\server\\share\\file.txt",
        "//server/share/file.txt",
        "data/ok.md:hidden",
        "data/ok.md::$DATA",
        "NUL",
        "data/COM1.txt",
        "data/ok.md.",
        "data/ok.md ",
        "data/\x00ok.md",
    ],
)
def test_paths_that_leave_the_project_are_refused(proj: Project, path: str) -> None:
    with pytest.raises(PermissionDenied):
        EVERYTHING.check_file(proj, path, "read", node="n")


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".ENV",
        ".Env",
        ".env.local",
        "data/../.env",
        "data/.env",
        "data/.env.production",
        ".git/config",
        ".GIT/config",
        ".git",
        ".texo/runs.db",
        ".Texo/runs.db",
        "data/../.texo/runs.db",
        "data/id_dsa",
        "data/server.ppk",
        "data/server.pkcs12",
        "data/passwords.kdbx",
        "data/secret.gpg",
        "_netrc",
        ".pgpass",
        ".vault-token",
        ".kube/config",
        ".docker/config.json",
        ".azure/accessTokens.json",
    ],
)
def test_secrets_and_history_are_never_reachable(proj: Project, path: str) -> None:
    for mode in ("read", "write"):
        with pytest.raises(PermissionDenied):
            EVERYTHING.check_file(proj, path, mode, node="n")  # type: ignore[arg-type]  # literal loop


def test_symlink_out_of_the_project_is_refused(proj: Project, tmp_path: Path) -> None:
    link = proj.root / "data" / "escape.txt"
    try:
        link.symlink_to(tmp_path / "outside.txt")
    except OSError:
        pytest.skip("this system does not allow creating symlinks")
    with pytest.raises(PermissionDenied, match="outside the project"):
        EVERYTHING.check_file(proj, "data/escape.txt", "read", node="n")


def test_symlinked_folder_out_of_the_project_is_refused(proj: Project, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    link = proj.root / "data" / "linked"
    try:
        link.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    except OSError:
        pytest.skip("this system does not allow creating symlinks")
    with pytest.raises(PermissionDenied, match="outside the project"):
        EVERYTHING.check_file(proj, "data/linked/new.txt", "write", node="n")


def test_a_symlink_to_the_env_file_is_refused(proj: Project) -> None:
    link = proj.root / "data" / "innocent.txt"
    try:
        link.symlink_to(proj.root / ".env")
    except OSError:
        pytest.skip("this system does not allow creating symlinks")
    with pytest.raises(PermissionDenied, match="never available"):
        EVERYTHING.check_file(proj, "data/innocent.txt", "read", node="n")


def test_traversal_through_a_tool_in_a_flow(make_flow: FlowFactory, project_copy: Path) -> None:
    toml = project_copy / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8")
        + '\n[tools.read_file]\nfunction = "texoflow.tools:read_file"\n',
        encoding="utf-8",
    )
    (project_copy.parent / "outside.txt").write_text("secret", encoding="utf-8")
    flow = make_flow(
        """
        nodes:
          call: {type: tool, tool: read_file, input: {path: ../outside.txt}}
        permissions:
          files: {read: ["**"]}
        """
    )
    result = flow.run()
    assert result.status == "failed"
    assert "File '../outside.txt' is outside the project folder." in (result.error or "")
    assert "secret" not in str(result.nodes)


@pytest.mark.parametrize(
    "path",
    [
        "prod.env",
        "data/id_rsa",
        "data/id_ed25519.pub",
        "data/server.pem",
        "data/tls.key",
        ".ssh/config",
        ".aws/credentials",
        ".npmrc",
        ".pypirc",
        ".netrc",
        ".git-credentials",
    ],
)
def test_common_secret_files_are_never_reachable(proj: Project, path: str) -> None:
    with pytest.raises(PermissionDenied):
        EVERYTHING.check_file(proj, path, "read", node="n")


@pytest.mark.parametrize(
    "path",
    [
        "tools.py",
        "data/helper.py",
        "texo.toml",
        "agents/researcher.agent.yaml",
        "workflows/main.flow.yaml",
        "prompts/system.md",
        ".github/workflows/ci.yml",
    ],
)
def test_code_and_config_may_be_read_but_never_written(proj: Project, path: str) -> None:
    # Writing code or config would run it next time.
    with pytest.raises(PermissionDenied):
        EVERYTHING.check_file(proj, path, "write", node="n")


def test_data_files_may_still_be_written(proj: Project) -> None:
    real = EVERYTHING.check_file(proj, "data/out.json", "write", node="n")
    assert real.name == "out.json"


def test_an_empty_grant_allows_nothing() -> None:
    # No layers means no permissions, not all of them.
    empty = Grant(())
    assert not empty.private_network
    assert not empty.allows_host("example.com")
    with pytest.raises(PermissionDenied):
        empty.check_secret("openai", node="n")
