"""The Studio can draw every icon an agent's file may name, and each one moves at work."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

from texoflow.spec.agent import AgentIcon

NODES = Path(__file__).parents[2] / "frontend" / "src" / "nodes"


def test_every_agent_icon_is_drawn_and_moves() -> None:
    source = (NODES / "glyphs.tsx").read_text(encoding="utf-8")
    drawings = source.partition("export const AGENT = {")[2].partition("} satisfies")[0]
    parts = re.split(r"^  (\w+): \(", drawings, flags=re.MULTILINE)[1:]
    drawn = dict(zip(parts[::2], parts[1::2], strict=True))
    assert list(drawn) == list(get_args(AgentIcon))

    style = (NODES / "nodes.css").read_text(encoding="utf-8")
    for name, drawing in drawn.items():
        motion = re.search(r"move (move-\w+)", drawing)
        assert motion, f"{name} has no part that moves"
        assert f".tile-working .{motion[1]}" in style, f"{motion[1]} has no animation"
