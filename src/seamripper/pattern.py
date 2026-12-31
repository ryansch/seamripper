"""A pattern read from a PDF: its true-size pieces per size, before it goes to the library."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from shapely.geometry import Polygon

from seamripper.testsquare import SquareCheck


@dataclass
class Piece:
    size: str  # e.g. "15in"
    number: str  # as printed, e.g. "2A"
    name: str  # as printed, e.g. "BEAK"
    cut_count: int
    mode: Literal["cut", "trace"]
    polygon: Polygon  # mm, y down, in the coordinates of the page it was read from
    page: int  # 0-based page carrying the piece's label

    @property
    def slug(self) -> str:
        return f"{self.number}-{self.name}".lower()


@dataclass
class ImportedPattern:
    slug: str
    title: str
    source_sha256: str
    sizes: list[str]
    pieces: list[Piece]
    checks: list[SquareCheck]
    ignored: list[str]  # shapes that were not made into pieces, one line each
