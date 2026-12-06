#!/usr/bin/env python3
"""Generate clearly-labeled SYNTHETIC sample PDFs for offline testing.

These are NOT real benchmark documents. They exist so Phase 0-1 work can proceed
without user-supplied PDFs. For real quality measurement, drop public-domain or
licensed PDFs into `samples/benchmarks/` (digital / scanned / complex).

Outputs into `samples/synthetic/`:
  - digital-simple-12p.pdf     (text-layer only; headings, paragraphs, lists)
  - complex-12p.pdf            (two-column, table, formula-like text, figure, captions)
  - scanned-good-12p.pdf       (image-only, high DPI render, no text layer)
  - scanned-poor-12p.pdf       (image-only, low DPI render, no text layer)
and 10-page cuts `*-10p.pdf` for each.

Requires PyMuPDF. Run:  python samples/make_synthetic_samples.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf as fitz

HERE = Path(__file__).resolve().parent
OUT = HERE / "synthetic"

TITLE = "The Quiet Machinery of Everyday Life"

PARAS = [
    (
        "A public library is a small machine for turning scarcity into sharing. "
        "Every book on the shelf has already paid for itself many times over, because "
        "one copy can serve a reader, then another, then a classroom, across years."
    ),
    (
        "Consider the ordinary act of borrowing. A person walks in, finds a title, "
        "takes it home, reads it slowly, and returns it slightly worn. Nothing is "
        "consumed. The only resource spent is attention, and attention, once given, "
        "cannot be reclaimed."
    ),
    (
        "Cities learned this lesson early. Carnegie libraries, built at the turn of "
        "the twentieth century, were not charity. They were infrastructure, like "
        "paving a street, because a reader who learns to read earns, votes, and "
        "teaches a child, and the city is richer for it."
    ),
    (
        "The same arithmetic reappears in software. A function written once can run "
        "a billion times. A document written once can be translated once and read "
        "everywhere. The cost lives at the front; the benefit repeats."
    ),
    (
        "Translation is a particular kind of sharing. A text in one language is a "
        "door that most readers cannot open. Translation widens the door without "
        "moving the house, and good translation keeps the sound of the original "
        "while letting it speak in a new tongue."
    ),
    (
        "Machines now help with this work. A large language model can draft a "
        "translation in seconds, but it can also invent a number, drop a clause, or "
        "flatten a voice. Speed without checking is not sharing; it is noise."
    ),
    (
        "That is why structure matters. A paragraph, a heading, a table cell, a "
        "footnote: each has a job. Keep the parts in order, preserve the numbers, "
        "leave the formulas alone, and the reader can trust what arrives."
    ),
    (
        "None of this is free. Someone pays for the paper, the electricity, the "
        "model, the proofreader. The question is never whether cost exists but "
        "whether the sharing it buys is worth more than the cost."
    ),
]

HEADINGS = [
    "A machine for sharing",
    "The arithmetic of one copy",
    "What cities learned",
    "The same shape in software",
    "Translation as sharing",
    "Machines enter the work",
    "Why structure matters",
    "Nothing is free",
]

LIST_ITEMS = [
    "Read a book once; serve many readers.",
    "Keep numbers exactly as written.",
    "Preserve headings, lists, tables, and notes.",
    "Check every page before calling it done.",
]


def _add_text_page(doc: fitz.Document, page_no: int, *, title: bool = False) -> None:
    page = doc.new_page()
    width, height = page.rect.width, page.rect.height
    margin = 56.0
    if title and page_no == 1:
        page.insert_text((margin, margin + 24), TITLE, fontsize=22, fontname="hebo")
        page.insert_text((margin, margin + 52), "A synthetic sample document", fontsize=12, fontname="helv")
        y = margin + 90
    else:
        heading = HEADINGS[(page_no - 1) % len(HEADINGS)]
        page.insert_text((margin, margin + 18), heading, fontsize=15, fontname="hebo")
        page.insert_text((width - margin - 60, height - 30), f"Page {page_no}", fontsize=9, fontname="helv")
        y = margin + 44
    body = PARAS[(page_no - 1) % len(PARAS)]
    rect = fitz.Rect(margin, y, width - margin, height - margin)
    page.insert_textbox(rect, body + "\n\n" + PARAS[page_no % len(PARAS)], fontsize=11, fontname="helv")
    if page_no % 3 == 0:
        ly = height - margin - 80
        for i, item in enumerate(LIST_ITEMS):
            page.insert_text((margin + 10, ly + i * 14), "- " + item, fontsize=10, fontname="helv")


def make_digital(path: Path, pages: int = 12) -> None:
    doc = fitz.open()
    for p in range(1, pages + 1):
        _add_text_page(doc, p, title=True)
    doc.set_metadata({"title": TITLE, "author": "synthetic", "subject": "digital-simple synthetic sample"})
    doc.save(path)
    doc.close()


def _two_column(page: fitz.Page, text_left: str, text_right: str, y0: float) -> None:
    width, height = page.rect.width, page.rect.height
    margin = 48.0
    mid = width / 2
    gutter = 12.0
    h = height - y0 - margin
    page.insert_textbox(fitz.Rect(margin, y0, mid - gutter, y0 + h), text_left, fontsize=9.5, fontname="helv")
    page.insert_textbox(
        fitz.Rect(mid + gutter, y0, width - margin, y0 + h), text_right, fontsize=9.5, fontname="helv"
    )


def _draw_table(page: fitz.Page, x0: float, y0: float, rows: list[list[str]]) -> None:
    col_w = 90.0
    row_h = 18.0
    len(rows[0])
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            rect = fitz.Rect(x0 + c * col_w, y0 + r * row_h, x0 + (c + 1) * col_w, y0 + (r + 1) * row_h)
            page.draw_rect(rect, color=(0, 0, 0), width=0.6)
            page.insert_textbox(rect + (3, 3, -3, -3), cell, fontsize=8.5, fontname="helv")  # noqa: RUF005


def make_complex(path: Path, pages: int = 12) -> None:
    doc = fitz.open()
    width = height = None
    for p in range(1, pages + 1):
        page = doc.new_page()
        width, height = page.rect.width, page.rect.height
        margin = 48.0
        page.insert_text(
            (margin, margin + 16), HEADINGS[(p - 1) % len(HEADINGS)], fontsize=15, fontname="hebo"
        )
        y = margin + 40
        if p % 2 == 1:
            _two_column(page, PARAS[(p - 1) % len(PARAS)] * 2, PARAS[p % len(PARAS)] * 2, y)
        else:
            rect = fitz.Rect(margin, y, width - margin, height - margin - 140)
            page.insert_textbox(rect, PARAS[(p - 1) % len(PARAS)] * 2, fontsize=10, fontname="helv")
        if p % 3 == 0:
            rows = [
                ["Quantity", "Unit", "Value", "Source"],
                ["Length", "m", "3.50", "table 1"],
                ["Mass", "kg", "12.75", "table 1"],
                ["Time", "s", "0.125", "measured"],
                ["Ratio", "-", "0.333", "derived"],
            ]
            _draw_table(page, margin, height - margin - 110, rows)
            page.insert_text(
                (margin, height - margin - 8),
                f"Table {p // 3}: sample measurements.",
                fontsize=8,
                fontname="helv",
            )
        if p % 4 == 0:
            # figure: drawn shapes + caption
            fx0, fy0 = width - margin - 140, height - margin - 110
            page.draw_rect(fitz.Rect(fx0, fy0, fx0 + 120, fy0 + 70), color=(0.1, 0.2, 0.6), width=1.2)
            page.draw_circle(fitz.Point(fx0 + 60, fy0 + 35), 22, color=(0.6, 0.1, 0.1), width=1.2)
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 48, 48))
            pix.set_rect(pix.irect, (30, 120, 200))
            page.insert_image(fitz.Rect(fx0 + 36, fy0 + 13, fx0 + 84, fy0 + 61), stream=pix.tobytes("png"))
            page.insert_text((fx0, fy0 + 82), f"Figure {p // 4}: schematic.", fontsize=8, fontname="helv")
        if p % 5 == 0:
            page.insert_text(
                (margin, height - margin - 122),
                "E = m c^2    ;    sum_{i=1}^{n} x_i = X    ;    f'(x) = 2x",
                fontsize=9,
                fontname="helv",
            )
        page.insert_text((width - margin - 60, height - 24), f"Page {p}", fontsize=9, fontname="helv")
    doc.set_metadata({"title": TITLE + " (complex)", "subject": "complex synthetic sample"})
    doc.save(path)
    doc.close()


def make_scanned(src_digital: Path, path: Path, *, dpi: int, pages: int = 12) -> None:
    """Render a digital PDF to images and rebuild an image-only PDF (no text layer)."""
    src = fitz.open(src_digital)
    out = fitz.open()
    for i in range(min(pages, src.page_count)):
        page = src.load_page(i)
        pix = page.get_pixmap(dpi=dpi)
        img = pix.tobytes("jpeg")  # JPEG keeps synthetic scans small
        new_page = out.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=img)
    out.set_metadata({"title": TITLE + " (scanned)", "subject": f"scanned synthetic sample dpi={dpi}"})
    out.save(path)
    out.close()
    src.close()


def cut_pages(src: Path, dst: Path, n: int = 10) -> None:
    doc = fitz.open(src)
    keep = min(n, doc.page_count)
    doc.select(list(range(keep)))
    doc.save(dst)
    doc.close()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    digital = OUT / "digital-simple-12p.pdf"
    complex_pdf = OUT / "complex-12p.pdf"
    make_digital(digital)
    make_complex(complex_pdf)
    scanned_good = OUT / "scanned-good-12p.pdf"
    scanned_poor = OUT / "scanned-poor-12p.pdf"
    make_scanned(digital, scanned_good, dpi=150)
    make_scanned(digital, scanned_poor, dpi=72)
    for name, src in [
        ("digital-simple", digital),
        ("complex", complex_pdf),
        ("scanned-good", scanned_good),
        ("scanned-poor", scanned_poor),
    ]:
        cut_pages(src, OUT / f"{name}-10p.pdf", 10)
        print(f"wrote {src.name} and {name}-10p.pdf")
    return 0


if __name__ == "__main__":
    sys.exit(main())
