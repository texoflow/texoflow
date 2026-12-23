"""Refuse a release whose tag, version, kind and changelog do not fit together.

    python scripts/check_release.py v0.1.0rc1 true

The second argument says whether GitHub calls it a pre-release. Uses the standard library only: it
runs before anything is installed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
VERSION = re.compile(r"\d+\.\d+\.\d+(?P<pre>(?:a|b|rc)\d+)?")


def problems(tag: str, prerelease: bool, version: str, changelog: str) -> list[str]:
    found = []
    match = VERSION.fullmatch(version)
    if match is None:
        found.append(
            f"The version is {version}. Set it to one like 0.1.0 or 0.1.0rc1 in _version.py."
        )
    elif bool(match["pre"]) != prerelease:
        kind = "a pre-release" if match["pre"] else "a full release"
        found.append(f"{version} is {kind}. Set 'pre-release' on GitHub to match.")
    if tag != f"v{version}":
        found.append(f"The tag is {tag}, but the version is {version}. Tag it v{version}.")
    if not re.search(rf"^## \[{re.escape(version)}\]", changelog, re.MULTILINE):
        found.append(f"CHANGELOG.md has no '## [{version}]' section. Add one.")
    return found


def main(tag: str, prerelease: str) -> int:
    source = (ROOT / "src" / "texoflow" / "_version.py").read_text(encoding="utf-8")
    match = re.search(r'__version__ = "([^"]+)"', source)
    version = match[1] if match else "missing"
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = problems(tag, prerelease == "true", version, changelog)
    sys.stdout.write("\n".join(found or [f"{tag} is ready to build."]) + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
