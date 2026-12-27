"""``*.layout.json``: canvas positions, kept apart from the flow so logic diffs stay clean."""

from __future__ import annotations

from pydantic import Field

from texoflow.spec.common import SpecModel

MAX_COORDINATE = 1_000_000.0


class Position(SpecModel):
    """Where a step lies on the canvas."""

    x: float = Field(ge=-MAX_COORDINATE, le=MAX_COORDINATE)
    y: float = Field(ge=-MAX_COORDINATE, le=MAX_COORDINATE)


class Viewport(SpecModel):
    """The part of the canvas that was on screen."""

    x: float = 0.0
    y: float = 0.0
    zoom: float = Field(default=1.0, gt=0, le=10)


class Layout(SpecModel):
    """Node positions by id. Unknown ids are ignored when the flow loads."""

    version: int = 1
    positions: dict[str, Position] = Field(default_factory=dict)
    viewport: Viewport = Field(default_factory=Viewport)
