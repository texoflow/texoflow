"""The GitHub workflows keep to the rules that protect a release (docs: guide/security.md)."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from texoflow.spec import parse_yaml

ROOT = Path(__file__).parents[1]
FOLDER = ROOT / ".github" / "workflows"
FILES = sorted(FOLDER.glob("*.yml"))


def workflow(name: str) -> Any:
    return parse_yaml((FOLDER / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_actions_are_pinned_to_a_commit(file: Path) -> None:
    """A tag can be moved to other code; a commit cannot."""
    uses = re.findall(r"uses: (.+)", file.read_text(encoding="utf-8"))
    assert uses
    for line in uses:
        pinned = re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line)
        ours = ("./.github/workflows/ci.yml", "./.github/workflows/macos.yml")
        assert pinned or line in ours, line


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_jobs_get_as_few_rights_as_they_need(file: Path) -> None:
    data = workflow(file.name)
    assert data["permissions"] == {"contents": "read"}
    for name, job in data["jobs"].items():
        expected = {"id-token": "write"} if name.startswith("publish-") else None
        assert job.get("permissions") == expected, name


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_no_secrets_and_no_text_from_outside_in_a_script(file: Path) -> None:
    text = file.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "pull_request_target" not in text
    for job in workflow(file.name)["jobs"].values():
        for step in job.get("steps", []):
            assert "${{" not in step.get("run", ""), step
            if "actions/checkout" in step.get("uses", ""):
                assert step["with"]["persist-credentials"] is False


def test_a_release_needs_the_checks_to_pass_on_a_mac() -> None:
    ci = workflow("ci.yml")["jobs"]
    mac = workflow("macos.yml")["jobs"]["check"]
    assert workflow("release.yml")["jobs"]["check"] == {"uses": "./.github/workflows/ci.yml"}
    assert ci["macos"]["uses"] == "./.github/workflows/macos.yml"
    # GitHub often has no Mac with Apple silicon to give, and that alone would stop a release.
    assert ci["macos"]["with"]["machine"].endswith("-intel")
    assert "macos-latest" in mac["runs-on"]  # so those are tried on their own
    versions = [
        step["env"]["UV_PYTHON"] for step in mac["steps"] if "UV_PYTHON" in step.get("env", {})
    ]
    supported = ci["check"]["strategy"]["matrix"]["python"]
    assert versions == [supported[0], "3.13", supported[-1]]
    for part in (ci["check"], ci["macos"], mac, *mac["steps"]):
        assert "continue-on-error" not in part
    assert "if" not in ci["macos"]


def test_the_package_names_the_python_versions_that_are_checked() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    named = [
        line.rsplit(" ", 1)[-1]
        for line in project["classifiers"]
        if line.startswith("Programming Language :: Python :: 3.")
    ]
    assert named == workflow("ci.yml")["jobs"]["check"]["strategy"]["matrix"]["python"]
    assert project["requires-python"] == f">={named[0]}"


def test_nothing_runs_between_building_the_packages_and_uploading_them() -> None:
    steps = workflow("release.yml")["jobs"]["build"]["steps"]
    built = next(i for i, step in enumerate(steps) if step.get("run", "").startswith("uv build"))
    assert "--require-hashes" in steps[built]["run"]
    assert steps[built + 1]["uses"].startswith("actions/upload-artifact@")
    # "uv run" without --only-group would build the project, with tools nobody has pinned.
    for step in steps[built + 1 :]:
        assert "uv run" not in step.get("run", "") or "--only-group dev" in step["run"]


def test_packages_are_fetched_by_number() -> None:
    """A package from PyPI that "try" installs could put other files under the same name."""
    jobs = workflow("release.yml")["jobs"]
    assert jobs["build"]["outputs"]["packages"] == "${{ steps.packages.outputs.artifact-id }}"
    fetched = [
        step["with"]
        for job in jobs.values()
        for step in job.get("steps", [])
        if "download-artifact" in step.get("uses", "")
    ]
    wanted = {"artifact-ids": "${{ needs.build.outputs.packages }}", "path": "dist"}
    assert fetched == [wanted] * 3


def test_publishing_only_uploads_what_was_built_and_tried() -> None:
    jobs = workflow("release.yml")["jobs"]
    assert jobs["build"]["needs"] == "check"
    for name, environment in (("publish-testpypi", "testpypi"), ("publish-pypi", "pypi")):
        job = jobs[name]
        assert job["needs"] == ["build", "try"]
        assert job["environment"]["name"] == environment
        assert [step["uses"].split("@")[0] for step in job["steps"]] == [
            "actions/download-artifact",
            "pypa/gh-action-pypi-publish",
        ]
    # A pre-release never reaches PyPI, and a full one never stops at TestPyPI.
    assert jobs["publish-testpypi"]["if"] == "${{ github.event.release.prerelease }}"
    assert jobs["publish-pypi"]["if"] == "${{ !github.event.release.prerelease }}"
    assert "test.pypi.org" in jobs["publish-testpypi"]["steps"][-1]["with"]["repository-url"]
    assert "with" not in jobs["publish-pypi"]["steps"][-1]


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_release", ROOT / "scripts" / "check_release.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOG = "## [Unreleased]\n\n## [0.1.0] - 2027-01-01\n\n## [0.1.0rc1] - 2026-12-31\n"


@pytest.mark.parametrize(
    ("tag", "prerelease", "version", "said"),
    [
        ("v0.1.0", False, "0.1.0", None),
        ("v0.1.0rc1", True, "0.1.0rc1", None),
        ("v0.1.0rc1", False, "0.1.0rc1", "is a pre-release"),
        ("v0.1.0", True, "0.1.0", "is a full release"),
        ("v0.1.1", False, "0.1.0", "Tag it v0.1.0"),
        ("0.1.0", False, "0.1.0", "Tag it v0.1.0"),
        ("v0.1.0.dev0", True, "0.1.0.dev0", "Set it to one like"),
        ("v0.2.0", False, "0.2.0", "no '## [0.2.0]' section"),
    ],
)
def test_a_release_has_to_fit_together(
    script: ModuleType, tag: str, prerelease: bool, version: str, said: str | None
) -> None:
    found = script.problems(tag, prerelease, version, LOG)
    assert len(found) == (1 if said else 0)
    assert said is None or said in found[0]


def test_the_version_is_read_from_the_package(
    script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    from texoflow import __version__

    assert script.main("v9.9.9", "false") == 1
    assert __version__ in capsys.readouterr().out
