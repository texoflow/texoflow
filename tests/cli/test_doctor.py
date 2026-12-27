"""``texo doctor`` finds a planted key without ever printing it, and checks the setup."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.cli.doctor import scan
from texoflow.security.secrets import allow_host, set_secret

FAKE_KEY = "sk-proj-Zx9TESTONLYnotarealkey0000000000"
ENV_KEY = "sk-ant-TESTONLYinenvfile000000000000000"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f'client = OpenAI(api_key="{FAKE_KEY}")', "an OpenAI-style key"),
        (f"ANTHROPIC={ENV_KEY}", "an Anthropic key"),
        ("token: ghp_" + "a1" * 15, "a GitHub token"),
        ("key = AIza" + "B" * 35, "a Google API key"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "an AWS access key"),
    ],
)
def test_planted_keys_are_found(texo: Texo, workdir: Path, text: str, kind: str) -> None:
    texo("init")
    (workdir / "src").mkdir()
    (workdir / "src" / "app.py").write_text(f"# settings\n{text}\n", encoding="utf-8")
    result = texo("doctor")
    assert result.exit_code == 1
    assert f"leak  src/app.py:2: looks like {kind}" in result.stdout
    secret_part = text.rsplit("=", 1)[-1].rsplit(":", 1)[-1].strip(' "()')
    assert secret_part not in result.stdout + result.stderr  # never printed


def test_env_files_are_noted_but_never_read(texo: Texo, workdir: Path) -> None:
    texo("init")
    (workdir / ".env").write_text(f"ANTHROPIC_API_KEY={ENV_KEY}\n", encoding="utf-8")
    result = texo("doctor")
    assert result.exit_code == 0
    assert ".env exists. Texo Flow never reads it" in result.stdout
    assert ENV_KEY not in result.stdout
    assert "leak" not in result.stdout


def test_ignored_folders_are_skipped(workdir: Path) -> None:
    for folder in [".git", "node_modules", ".venv", ".texo"]:
        (workdir / folder).mkdir()
        (workdir / folder / "x.txt").write_text(FAKE_KEY, encoding="utf-8")
    (workdir / "image.png").write_bytes(b"\x89PNG\x00\x00" + FAKE_KEY.encode())
    assert scan(workdir).leaks == []


def test_a_key_in_a_powershell_file_is_found(workdir: Path) -> None:
    # Windows PowerShell 5.1 writes UTF-16 for `>`: every second byte is zero.
    (workdir / "out.txt").write_text(f"key\n{FAKE_KEY}\n", encoding="utf-16")
    (leak,) = scan(workdir).leaks
    assert (leak.path, leak.line, leak.kind) == ("out.txt", 2, "an OpenAI-style key")


def test_what_was_not_read_is_said(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    texo("init", "--bare")
    monkeypatch.setattr("texoflow.cli.doctor.MAX_FILE_BYTES", 1000)
    (workdir / "big.log").write_text(f"{FAKE_KEY}\n" + "x" * 2000, encoding="utf-8")
    assert [leak.line for leak in scan(workdir).leaks] == [1]  # the first part is still read
    (workdir / "big.log").write_text("x" * 2000 + FAKE_KEY, encoding="utf-8")
    result = texo("doctor")
    assert "not read to the end" in result.stdout
    assert "big.log" in result.stdout
    assert "no API keys in the files it read" in result.stdout
    assert "ok  no API keys found" not in result.stdout

    monkeypatch.setattr("texoflow.cli.doctor.MAX_FILES", 1)
    assert "only the first 1 files were read" in texo("doctor").stdout


def test_a_file_instead_of_a_folder_is_refused(texo: Texo, workdir: Path) -> None:
    # Nothing was read before, and doctor said that there were no keys.
    (workdir / "app.py").write_text(FAKE_KEY, encoding="utf-8")
    result = texo("doctor", "app.py")
    assert result.exit_code == 1
    assert "app.py is a file, not a folder." in result.stderr.replace("\n", "")
    assert "no API keys found" not in result.stdout


def test_one_folder_of_a_project_can_be_checked(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    texo("init", "--bare")
    for name, text in (("a", "x"), ("b", FAKE_KEY), ("c", "x")):
        (workdir / name).mkdir()
        (workdir / name / "app.py").write_text(text, encoding="utf-8")
    whole = texo("doctor")
    assert "leak  b/app.py:1" in whole.stdout

    # In a project with too many files, doctor itself says to look at one folder at a time.
    monkeypatch.setattr("texoflow.cli.doctor.MAX_FILES", 1)
    assert "texo doctor <folder>" in texo("doctor").stdout
    one = texo("doctor", "b")
    assert one.exit_code == 1
    assert "leak  b/app.py:1" in one.stdout  # still named as seen from the project
    clean = texo("doctor", "c")
    assert clean.exit_code == 0
    assert "ok  no API keys found in c\n" in clean.stdout


def test_clean_project(texo: Texo, workdir: Path) -> None:
    texo("init")
    result = texo("doctor")
    assert result.exit_code == 0
    assert "ok  no API keys found" in result.stdout
    assert "ok  everything looks right" in result.stdout


def test_missing_and_stored_provider_keys(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    toml = workdir / "texo.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            '# [providers.openai]\n# kind = "openai_compat"\n# api_key = "secret:openai"',
            '[providers.openai]\nkind = "openai_compat"\napi_key = "secret:openai"',
        ),
        encoding="utf-8",
    )
    missing = texo("doctor")
    assert missing.exit_code == 1
    assert "key 'openai' for provider 'openai' is not stored" in missing.stdout
    assert "texo secrets set openai" in missing.stdout
    set_secret("openai", "sk-test-0123456789abcdef0123")
    stored = texo("doctor")
    assert stored.exit_code == 0
    assert "key 'openai' for provider 'openai' is stored" in stored.stdout
    assert "sk-test-0123456789abcdef0123" not in stored.stdout


def test_broken_workflow_is_a_problem(texo: Texo, workdir: Path) -> None:
    texo("init")
    (workdir / "workflows" / "bad.flow.yaml").write_text("version: 1\n", encoding="utf-8")
    result = texo("doctor")
    assert result.exit_code == 1
    assert "1 of 2 workflows have errors; see texo lint" in result.stdout


def test_outside_a_project(texo: Texo) -> None:
    result = texo("doctor")
    assert result.exit_code == 0
    assert "no texo.toml here" in result.stdout


def test_missing_gitignore_entry_is_noted(texo: Texo, workdir: Path) -> None:
    texo("init")
    (workdir / ".gitignore").unlink()
    assert ".texo/ (run history) is not in .gitignore" in texo("doctor").stdout


def test_a_key_that_may_not_go_to_its_host_is_reported(texo: Texo, workdir: Path) -> None:
    texo("init")
    config = workdir / "texo.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + '\n[providers.gate]\nkind = "openai_compat"\nbase_url = "https://gateway.test/v1"\n'
        'api_key = "secret:gate"\n',
        encoding="utf-8",
    )
    set_secret("gate", "abcdefgh12345678")
    result = texo("doctor")
    assert result.exit_code == 1
    assert "texo secrets allow gate gateway.test" in result.stdout.replace("\n", " ")
    allow_host("gate", "gateway.test")
    assert texo("doctor").exit_code == 0


def test_a_secret_of_a_step_that_may_not_go_to_its_host_is_reported(
    texo: Texo, workdir: Path
) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "post.flow.yaml").write_text(
        "version: 1\nname: post\ninputs: {xs: {type: array}}\nnodes:\n"
        "  m:\n    type: map\n    over: $inputs.xs\n"
        "    node: {type: http, url: 'https://API.blog.test/x', auth: {secret: blog}}\n"
        "permissions: {network: [api.blog.test], secrets: [blog]}\n",
        encoding="utf-8",
    )
    set_secret("blog", "abcdefgh12345678")
    result = texo("doctor")
    assert result.exit_code == 1
    said = " ".join(result.stdout.split())
    assert "secret 'blog' for workflow 'post' is stored, but may not go to api.blog.test" in said
    assert "texo secrets allow blog api.blog.test" in said
    assert "abcdefgh12345678" not in said
    allow_host("blog", "api.blog.test")
    assert texo("doctor").exit_code == 0


def test_keys_in_the_environment_count_where_they_are_allowed(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    texo("init")
    config = workdir / "texo.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + '\n[providers.a]\nkind = "anthropic"\napi_key = "secret:mine"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TEXO_SECRET_MINE", "abcdefgh12345678")
    assert texo("doctor").exit_code == 1  # not read unless the switch is on
    monkeypatch.setenv("TEXO_ALLOW_ENV_SECRETS", "1")
    result = texo("doctor")
    assert result.exit_code == 0
    assert "is in the environment" in result.stdout
    assert "abcdefgh12345678" not in result.stdout


def test_a_key_in_a_file_name_is_not_printed(texo: Texo, workdir: Path) -> None:
    texo("init")
    (workdir / f"{FAKE_KEY}.txt").write_text(FAKE_KEY, encoding="utf-8")
    result = texo("doctor")
    assert result.exit_code == 1
    assert FAKE_KEY not in result.stdout.replace("\n", "")
