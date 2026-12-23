"""The colour tokens keep their contrast, and the design lint catches what it should."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from texoflow.spec.agent import THREAD_COLOURS

FRONTEND = Path(__file__).parents[2] / "frontend"
TOKENS = {
    name: {"light": light, "dark": dark}
    for name, light, dark in re.findall(
        r"--([\w-]+): light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\);",
        (FRONTEND / "src" / "theme" / "tokens.css").read_text(encoding="utf-8"),
    )
}
PAPERS = ["ground", "canvas", "track", "surface", "surface-quiet", "surface-hover", "raised"]
DYES = [*THREAD_COLOURS, "undyed"]

TEXT = [
    *((ink, paper) for ink in ("ink", "ink-muted") for paper in PAPERS),
    # The foot of a card.
    *((ink, f"wash-{name}") for ink in ("ink", "ink-muted") for name in DYES),
    *((ink, "indigo-soft") for ink in ("ink", "ink-muted")),
    *((ink, "saffron-soft") for ink in ("ink", "ink-muted", "saffron-text")),
    ("ink", "madder-soft"),
    # A state in words, on a panel or on the foot of any card.
    *(
        (word, paper)
        for word in ("saffron-text", "madder", "weld")
        for paper in ("surface", "surface-quiet", *(f"wash-{name}" for name in DYES))
    ),
    ("indigo", "surface"),
    ("on-action", "action"),
    ("on-action", "action-strong"),
    ("on-run", "run"),
    ("on-run", "run-strong"),
]
GRAPHICS = [
    *(
        (mark, paper)
        for mark in ("indigo", "saffron", "madder", "weld", *(f"thread-{name}" for name in DYES))
        for paper in ("ground", "canvas", "surface")
    ),
    *(("line-strong", paper) for paper in ("surface", "surface-quiet")),
    # An icon on its tile.
    *(("on-tile", f"thread-{name}") for name in DYES),
    *((f"mark-{kind}", f"tile-{kind}") for kind in ("fixed", "model", "person", "router")),
    ("run-mark", "run"),
    # The bright thread on the darker one it runs along.
    ("live", "live-deep"),
    ("live-deep", "canvas"),
    # Round the agent at work, and round its card.
    *(("live-line", paper) for paper in ("canvas", "surface")),
    *(("action", paper) for paper in ("canvas", "surface")),
]


def luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(a: str, b: str) -> float:
    light, dark = sorted((luminance(a), luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize(("pairs", "least"), [(TEXT, 4.5), (GRAPHICS, 3.0)], ids=["text", "marks"])
def test_contrast(theme: str, pairs: list[tuple[str, str]], least: float) -> None:
    ratios = {(a, b): contrast(TOKENS[a][theme], TOKENS[b][theme]) for a, b in pairs}
    assert {pair: round(r, 2) for pair, r in ratios.items() if r < least} == {}


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="needs Node.js")
@pytest.mark.parametrize(
    ("line", "problem"),
    [
        (".a { color: #ff0000; }", "raw hex colour"),
        (".a { color: rgb(1 2 3); }", "raw colour"),
        (".a { background: white; }", "named colour"),
        (".a { font-size: 13px; }", "raw font size"),
        (".a { border-radius: 9px; }", "raw radius"),
        (".a { background: linear-gradient(var(--a), var(--b)); }", "gradient"),
        (".a { text-transform: uppercase; }", "all-caps text"),
        ("@import 'https://fonts.example/a.css';", "address on another site"),
        ('.a::before { content: "\N{SPARKLES}"; }', "emoji"),
        (".a { color: var(--ink); font-size: var(--text-12); }", None),
    ],
)
def test_design_lint(tmp_path: Path, line: str, problem: str | None) -> None:
    (tmp_path / "bad.css").write_text(line, encoding="utf-8")
    assert NODE is not None
    done = subprocess.run(  # noqa: S603 - our own script, with fixed arguments
        [NODE, str(FRONTEND / "scripts" / "check-tokens.mjs"), str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == (0 if problem is None else 1)
    assert problem is None or problem in done.stderr
