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
PAPERS = ["ground", "surface", "surface-quiet", "surface-hover"]
CLOTH = ["cloth", "weave"]
BEAM = ["beam", "beam-surface", "beam-hover"]
THREADS = [f"thread-{name}" for name in (*THREAD_COLOURS, "undyed")]

TEXT = [
    *((ink, paper) for ink in ("ink", "ink-muted") for paper in (*PAPERS, *CLOTH)),
    *((ink, paper) for ink in ("beam-ink", "beam-ink-muted") for paper in BEAM),
    *(("beam", accent) for accent in ("beam-accent", "beam-accent-strong")),
    ("beam-ink", "beam-madder-soft"),
    ("on-run", "run"),
    ("on-run", "run-strong"),
    # An icon on its disc, and a saffron or red word on the canvas.
    ("indigo", "indigo-soft"),
    ("ink-muted", "surface-hover"),
    *((ink, "surface") for ink in ("indigo", "saffron-text", "madder", "weld")),
    *((ink, "indigo-soft") for ink in ("ink", "ink-muted")),
    ("ink", "madder-soft"),
    *((ink, "saffron-soft") for ink in ("ink", "ink-muted", "saffron-text")),
    ("on-indigo", "indigo"),
    ("on-indigo", "indigo-strong"),
    # A monogram: letters on the agent's colour, or on grey when the agent is missing.
    *(("surface", f"thread-{name}") for name in THREAD_COLOURS),
    ("surface", "ink-muted"),
]
GRAPHICS = [
    *(
        (mark, paper)
        for mark in ("line-strong", "indigo", "saffron", "madder", "weld", *THREADS)
        for paper in ("ground", "surface", *CLOTH)
    ),
    # On the beam, where the controls use its own colours.
    *((f"beam-{mark}", "beam") for mark in ("line-strong", "accent", "weld", "madder", "saffron")),
    ("run", "beam"),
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
