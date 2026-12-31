"""Generate small test PDFs from raw content streams (no real patterns committed)."""

from pathlib import Path

import pikepdf

PT_PER_MM = 72 / 25.4
DEFAULT_SIZE_PT = (583.654, 763.654)


def mm(v: float) -> float:
    """Millimetres to PDF points."""
    return v * PT_PER_MM


def square_ops(
    x_mm: float, y_mm: float, side_mm: float, page_h_pt: float = DEFAULT_SIZE_PT[1]
) -> str:
    """A stroked square whose top-left corner sits at (x_mm, y_mm) from the page's top-left."""
    x = mm(x_mm)
    y = page_h_pt - mm(y_mm) - mm(side_mm)
    s = mm(side_mm)
    return f"{x:.6f} {y:.6f} {s:.6f} {s:.6f} re S\n"


def make_pdf(path: Path, pages: list[str], size_pt=DEFAULT_SIZE_PT) -> Path:
    """Write a PDF with one page per raw content stream, sharing a /F1 Helvetica font."""
    pdf = pikepdf.new()
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
            Encoding=pikepdf.Name.WinAnsiEncoding,
        )
    )
    resources = pdf.make_indirect(pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)))
    w, h = size_pt
    for content in pages:
        page = pikepdf.Dictionary(
            Type=pikepdf.Name.Page,
            MediaBox=[0, 0, w, h],
            Resources=resources,
            Contents=pdf.make_stream(content.encode("latin-1")),
        )
        pdf.pages.append(pikepdf.Page(page))
    pdf.save(path)
    return Path(path)
