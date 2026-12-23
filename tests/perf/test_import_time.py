"""``import texoflow`` is quick: it must not slow down the program that uses it."""

from __future__ import annotations

import re
import subprocess
import sys

LIMIT_MS = 150


def import_ms() -> float:
    done = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", "import texoflow"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    # Each line gives a module: its own time, then the time with all it imports, in µs.
    (total,) = re.findall(r"\|\s*(\d+) \| texoflow$", done.stderr, re.MULTILINE)
    return int(total) / 1000


def test_import_time() -> None:
    assert min(import_ms() for _ in range(5)) < LIMIT_MS
