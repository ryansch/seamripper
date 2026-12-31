"""Read stroked vector paths and positioned text runs from a PDF's content streams.

The walker (`ContentWalker`) interprets the graphics-state operators (q, Q, cm, d,
gs, Do) and hands every other operator to `operator()`, so readers for other
content (e.g. text) can subclass it without duplicating the state handling.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path

import pikepdf

from seamripper.units import PT_TO_MM

FLATTEN_TOLERANCE_MM = 0.05
_MAX_SUBDIVISION_DEPTH = 24

Matrix = tuple[float, float, float, float, float, float]
Point = tuple[float, float]

IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass(frozen=True)
class Stroke:
    page: int
    points: tuple[tuple[float, float], ...]
    dashed: bool
    closed: bool


@dataclass(frozen=True)
class TextRun:
    page: int
    text: str
    origin: tuple[float, float]  # mm from the page's top-left, y down; start on the baseline


def multiply(m: Matrix, n: Matrix) -> Matrix:
    """Return m × n (apply m first, then n), PDF row-vector convention."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (
        a * a2 + b * c2,
        a * b2 + b * d2,
        c * a2 + d * c2,
        c * b2 + d * d2,
        e * a2 + f * c2 + e2,
        e * b2 + f * d2 + f2,
    )


@dataclass
class GraphicsState:
    """The parts of the PDF graphics state the readers need. Copied on `q`."""

    ctm: Matrix = IDENTITY
    dashed: bool = False


def _dash_is_on(array) -> bool:
    return any(float(v) != 0 for v in array)


class ContentWalker:
    """Walks one page's content (and any Form XObjects it draws) with a graphics-state stack.

    Subclasses override `operator(op, operands)` to consume non-state operators and may
    override `new_state()` to carry extra graphics-state fields (they are saved/restored
    by q/Q along with the CTM).
    """

    def __init__(self, page: pikepdf.Page, page_index: int):
        self.page = page
        self.page_index = page_index
        x0, y0, x1, y1 = (float(v) for v in page.mediabox)
        self.left = min(x0, x1)
        self.top = max(y0, y1)
        self.gs = self.new_state()
        self._stack: list[GraphicsState] = []
        self._forms: list[tuple[int, int]] = []
        self._floor = 0  # a Q never pops below this (entries saved by enclosing forms)

    def new_state(self) -> GraphicsState:
        return GraphicsState()

    def to_mm(self, x: float, y: float) -> Point:
        """User-space point → mm from the page's top-left, y down."""
        a, b, c, d, e, f = self.gs.ctm
        dx = a * x + c * y + e
        dy = b * x + d * y + f
        return ((dx - self.left) * PT_TO_MM, (self.top - dy) * PT_TO_MM)

    def walk(self) -> None:
        self._run(self.page.obj, self.page.obj.get("/Resources"))

    def operator(self, op: str, operands: list) -> None:
        """Hook for every operator not handled by the walker itself."""

    def _run(self, stream_owner, resources) -> None:
        for operands, operator in pikepdf.parse_content_stream(stream_owner):
            op = str(operator)
            if op == "q":
                self._stack.append(copy.copy(self.gs))
            elif op == "Q":
                if len(self._stack) > self._floor:
                    self.gs = self._stack.pop()
            elif op == "cm":
                m = tuple(float(v) for v in operands)
                self.gs.ctm = multiply(m, self.gs.ctm)
            elif op == "d":
                self.gs.dashed = _dash_is_on(operands[0])
            elif op == "gs":
                self._ext_gstate(resources, operands[0])
            elif op == "Do":
                self._do(resources, operands[0])
            else:
                self.operator(op, operands)

    def _ext_gstate(self, resources, name) -> None:
        try:
            ext = resources["/ExtGState"][name]
        except (KeyError, TypeError):
            return
        dash = ext.get("/D")
        if dash is not None:
            self.gs.dashed = _dash_is_on(dash[0])

    def _do(self, resources, name) -> None:
        try:
            xobj = resources["/XObject"][name]
        except (KeyError, TypeError):
            return
        if xobj.get("/Subtype") != pikepdf.Name.Form:
            return
        key = xobj.objgen
        if key != (0, 0) and key in self._forms:
            return  # guard against self-referencing forms
        self._forms.append(key)
        self._stack.append(copy.copy(self.gs))
        base = len(self._stack)
        outer_floor, self._floor = self._floor, base
        try:
            matrix = xobj.get("/Matrix")
            if matrix is not None:
                self.gs.ctm = multiply(tuple(float(v) for v in matrix), self.gs.ctm)
            self._run(xobj, xobj.get("/Resources", resources))
        finally:
            del self._stack[base:]  # drop anything the form left unbalanced
            self._floor = outer_floor
            self.gs = self._stack.pop()
            self._forms.pop()


def _flatten_cubic(p0: Point, p1: Point, p2: Point, p3: Point, out: list[Point], depth=0) -> None:
    """Append points (excluding p0) of a polyline within the tolerance of the cubic."""
    if depth >= _MAX_SUBDIVISION_DEPTH or _flat_enough(p0, p1, p2, p3):
        out.append(p3)
        return
    # de Casteljau split at t = 0.5
    p01 = _mid(p0, p1)
    p12 = _mid(p1, p2)
    p23 = _mid(p2, p3)
    p012 = _mid(p01, p12)
    p123 = _mid(p12, p23)
    m = _mid(p012, p123)
    _flatten_cubic(p0, p01, p012, m, out, depth + 1)
    _flatten_cubic(m, p123, p23, p3, out, depth + 1)


def _mid(a: Point, b: Point) -> Point:
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _flat_enough(p0: Point, p1: Point, p2: Point, p3: Point) -> bool:
    # The curve lies in the hull of its control points, so if both inner control
    # points are within the tolerance of the chord p0–p3, so is the whole curve.
    return (
        _seg_dist(p1, p0, p3) <= FLATTEN_TOLERANCE_MM
        and _seg_dist(p2, p0, p3) <= FLATTEN_TOLERANCE_MM
    )


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        t = 0.0
    else:
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
    ex, ey = p[0] - a[0] - t * dx, p[1] - a[1] - t * dy
    return (ex * ex + ey * ey) ** 0.5


_STROKING_PAINT = {"S": False, "s": True, "B": False, "B*": False, "b": True, "b*": True}
_NON_STROKING_PAINT = {"f", "F", "f*", "n"}


class _StrokeReader(ContentWalker):
    def __init__(self, page: pikepdf.Page, page_index: int):
        super().__init__(page, page_index)
        self.strokes: list[Stroke] = []
        self._subpaths: list[tuple[list[Point], bool]] = []
        self._current: list[Point] | None = None
        self._point: Point | None = None  # current point, mm
        self._start: Point | None = None  # current subpath start, mm

    def operator(self, op: str, operands: list) -> None:
        if op == "m":
            self._finish_open()
            self._point = self._start = self.to_mm(*map(float, operands))
            self._current = [self._point]
        elif op == "l":
            self._line_to(self.to_mm(*map(float, operands)))
        elif op in ("c", "v", "y"):
            self._curve(op, [float(v) for v in operands])
        elif op == "h":
            self._close()
        elif op == "re":
            x, y, w, h = (float(v) for v in operands)
            self._finish_open()
            corners = [
                self.to_mm(x, y),
                self.to_mm(x + w, y),
                self.to_mm(x + w, y + h),
                self.to_mm(x, y + h),
            ]
            self._subpaths.append((corners, True))
            self._point = self._start = corners[0]
            self._current = None
        elif op in _STROKING_PAINT:
            if _STROKING_PAINT[op]:
                self._close()
            self._paint(stroke=True)
        elif op in _NON_STROKING_PAINT:
            self._paint(stroke=False)
        # W / W* (clipping) are ignored: pages are windows onto a larger drawing.

    def _ensure_current(self) -> list[Point]:
        if self._current is None:
            start = self._point if self._point is not None else (0.0, 0.0)
            self._start = start
            self._current = [start]
        return self._current

    def _line_to(self, p: Point) -> None:
        self._ensure_current().append(p)
        self._point = p

    def _curve(self, op: str, vals: list[float]) -> None:
        current = self._ensure_current()
        p0 = self._point if self._point is not None else current[-1]
        if op == "c":
            p1, p2, p3 = (self.to_mm(vals[i], vals[i + 1]) for i in (0, 2, 4))
        elif op == "v":
            p1 = p0
            p2, p3 = (self.to_mm(vals[i], vals[i + 1]) for i in (0, 2))
        else:  # y
            p1, p3 = (self.to_mm(vals[i], vals[i + 1]) for i in (0, 2))
            p2 = p3
        _flatten_cubic(p0, p1, p2, p3, current)
        self._point = p3

    def _close(self) -> None:
        if self._current is not None:
            pts = self._current
            if len(pts) > 1 and pts[-1] == pts[0]:
                pts = pts[:-1]
            self._subpaths.append((pts, True))
            self._current = None
            self._point = self._start

    def _finish_open(self) -> None:
        if self._current is not None:
            self._subpaths.append((self._current, False))
            self._current = None

    def _paint(self, stroke: bool) -> None:
        self._finish_open()
        if stroke:
            for pts, closed in self._subpaths:
                if len(pts) >= 2:
                    self.strokes.append(Stroke(self.page_index, tuple(pts), self.gs.dashed, closed))
        self._subpaths = []
        self._point = self._start = None


def read_strokes(pdf_path: Path) -> list[Stroke]:
    """Every stroked subpath in the PDF, in mm from each page's top-left (y down)."""
    strokes: list[Stroke] = []
    with pikepdf.open(pdf_path) as pdf:
        for index, page in enumerate(pdf.pages):
            reader = _StrokeReader(page, index)
            reader.walk()
            strokes.extend(reader.strokes)
    return strokes


@dataclass
class _TextState(GraphicsState):
    """Graphics state plus the text-state field the reader needs (saved by q/Q)."""

    leading: float = 0.0


def _decode(value) -> str:
    return bytes(value).decode("cp1252", errors="replace")


class _TextReader(ContentWalker):
    """Text matrix and line matrix are not graphics state: BT resets them, q/Q don't touch them."""

    def __init__(self, page: pikepdf.Page, page_index: int):
        super().__init__(page, page_index)
        self.runs: list[TextRun] = []
        self._tm: Matrix = IDENTITY
        self._tlm: Matrix = IDENTITY

    def new_state(self) -> GraphicsState:
        return _TextState()

    def operator(self, op: str, operands: list) -> None:
        if op == "BT":
            self._tm = self._tlm = IDENTITY
        elif op == "Tm":
            self._tm = self._tlm = tuple(float(v) for v in operands)
        elif op == "Td":
            self._move(*(float(v) for v in operands))
        elif op == "TD":
            tx, ty = (float(v) for v in operands)
            self.gs.leading = -ty
            self._move(tx, ty)
        elif op == "TL":
            self.gs.leading = float(operands[0])
        elif op == "T*":
            self._next_line()
        elif op == "Tj":
            self._emit(_decode(operands[0]))
        elif op == "'":
            self._next_line()
            self._emit(_decode(operands[0]))
        elif op == '"':
            self._next_line()
            self._emit(_decode(operands[2]))
        elif op == "TJ":
            self._emit("".join(_decode(v) for v in operands[0] if isinstance(v, pikepdf.String)))

    def _move(self, tx: float, ty: float) -> None:
        self._tm = self._tlm = multiply((1.0, 0.0, 0.0, 1.0, tx, ty), self._tlm)

    def _next_line(self) -> None:
        self._move(0.0, -self.gs.leading)

    def _emit(self, text: str) -> None:
        text = text.strip()
        if text:
            origin = self.to_mm(self._tm[4], self._tm[5])
            self.runs.append(TextRun(self.page_index, text, origin))


def read_text(pdf_path: Path) -> list[TextRun]:
    """One run per Tj / ' / \" / TJ, origin in mm from each page's top-left (y down)."""
    runs: list[TextRun] = []
    with pikepdf.open(pdf_path) as pdf:
        for index, page in enumerate(pdf.pages):
            reader = _TextReader(page, index)
            reader.walk()
            runs.extend(reader.runs)
    return runs
