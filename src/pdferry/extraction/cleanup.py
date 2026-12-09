"""Cleanup rules (roadmap §4.3): repeated headers/footers, page numbers, hyphenation,
multi-column reading order, footnote + reference detection. Pure functions; produces
a NEW element list; never mutates immutable source data."""

from __future__ import annotations

import re

from ..models import Element, ElementType

# ---- hyphenation ----
_HYPHEN_BREAK = re.compile(r"(\w)-\s*\n\s*(\w)", re.UNICODE)
_TRAILING_HYPHEN_SPACE = re.compile(r"(\w)-[ \t]+(\w)")


def fix_hyphenation(text: str) -> str:
    """Join words split by a hyphen at a line end. `inter-\nnational` -> `international`."""
    prev = text
    while True:
        cur = _HYPHEN_BREAK.sub(r"\1\2", prev)
        if cur == prev:
            break
        prev = cur
    return _TRAILING_HYPHEN_SPACE.sub(r"\1\2", prev)


# ---- page numbers ----
_PAGE_NUM_RES = [
    re.compile(r"^\s*\d{1,4}\s*$"),
    re.compile(r"^\s*[ivxlcdmIVXLCDM]{1,6}\s*$"),
    re.compile(r"^\s*(page|p\.?|pg\.?|seite|صفحه)\s*\.?\s*\d{1,4}\s*$", re.IGNORECASE),
    re.compile(r"^\s*\d{1,4}\s*(/|of)\s*\d{1,4}\s*$", re.IGNORECASE),
    re.compile(r"^\s*-\s*\d{1,4}\s*-\s*$"),
]


def is_page_number(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    return any(rx.match(t) for rx in _PAGE_NUM_RES)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


# "xxiv Foreword" / "Preface 12": folio + running title in one block.
_FOLIO = r"(?:\d{1,4}|[ivxlc]{1,7})"
_RUNNING_HEAD_RE = re.compile(rf"^(?:{_FOLIO}\s+\D.{{0,60}}|\D.{{0,60}}\s+{_FOLIO})$")


def _is_running_head(el: Element, page_height: float, body_size: float) -> bool:
    """Small-print folio+title in the top margin, even if seen on only a few pages."""
    if el.bbox is None or el.font_size is None or page_height <= 0:
        return False
    return (
        (el.bbox.y0 + el.bbox.y1) / 2 <= page_height * 0.12
        and el.font_size <= body_size * 0.85
        and bool(_RUNNING_HEAD_RE.match(" ".join(el.text.split())))
    )


def _in_top_or_bottom_margin(el: Element, page_height: float, margin_ratio: float = 0.12) -> bool:
    if el.bbox is None or page_height <= 0:
        return False
    top_zone = page_height * margin_ratio
    bottom_zone = page_height * (1 - margin_ratio)
    cy = (el.bbox.y0 + el.bbox.y1) / 2
    return cy <= top_zone or cy >= bottom_zone


def remove_repeated_headers_footers(
    elements: list[Element],
    page_heights: dict[int, float],
    *,
    repetition_ratio: float = 0.5,
    total_pages: int,
) -> tuple[list[Element], int]:
    """Remove elements repeated across pages in top/bottom margins + page numbers.

    Returns (kept_elements, removed_count). Repetition = text appears in margin on
    >= repetition_ratio of pages (and at least 2 pages). Page numbers removed always.
    """
    # count normalized text occurrences in margin zones
    counts: dict[str, int] = {}
    for el in elements:
        if not el.text.strip():
            continue
        if _in_top_or_bottom_margin(el, page_heights.get(el.page_number, 0.0)):
            key = _norm(el.text)
            counts[key] = counts.get(key, 0) + 1

    threshold = max(2, round(repetition_ratio * total_pages))
    repeated = {k for k, v in counts.items() if v >= threshold}

    sizes = sorted(el.font_size for el in elements if el.font_size and el.text.strip())
    body_size = sizes[len(sizes) // 2] if sizes else 0.0

    kept: list[Element] = []
    removed = 0
    for el in elements:
        if _is_running_head(el, page_heights.get(el.page_number, 0.0), body_size):
            removed += 1
            continue
        in_margin = _in_top_or_bottom_margin(el, page_heights.get(el.page_number, 0.0))
        if is_page_number(el.text) and in_margin:
            removed += 1
            continue
        if _norm(el.text) in repeated and in_margin:
            removed += 1
            continue
        kept.append(el)
    return kept, removed


# ---- reading order (multi-column) ----
def order_reading_order(boxes: list[tuple[float, float, float, float]], page_width: float) -> list[int]:
    """Return indices in reading order for a set of bboxes.

    Detects multi-column layout: splits at the largest horizontal gutter, orders
    columns left->right, top->bottom within column. Falls back to top->bottom,left->right.
    """
    n = len(boxes)
    if n == 0:
        return []
    if n == 1:
        return [0]

    mid = page_width / 2 if page_width else 0.0
    left = [i for i, b in enumerate(boxes) if (b[0] + b[2]) / 2 < mid]
    right = [i for i, b in enumerate(boxes) if (b[0] + b[2]) / 2 >= mid]

    def key(i: int) -> tuple[float, float]:
        b = boxes[i]
        return (round(b[1], 1), round(b[0], 1))

    # Two-column if both sides are populated and not heavily overlapping vertically
    if left and right and len(left) + len(right) == n:
        # require column separation: no element spans the middle much
        spanning = [i for i, b in enumerate(boxes) if b[0] < mid * 0.8 and b[2] > mid * 1.2]
        if not spanning:
            return sorted(left, key=key) + sorted(right, key=key)

    return sorted(range(n), key=key)


# ---- footnotes & references ----
_FOOTNOTE_MARK = re.compile(r"^\s*(\d{1,3}|[*†‡§])\s+")
_CAPTION_RE = re.compile(r"^\s*(figure|fig\.|table|tab\.|eq\.|equation)\s*\.?\s*\d", re.IGNORECASE)
_REFERENCE_HEADINGS = {"references", "bibliography", "works cited", "literature", "citations"}


def detect_footnotes(elements: list[Element], page_heights: dict[int, float]) -> list[Element]:
    """Re-type small bottom-of-page notes as FOOTNOTE. Returns new list (non-mutating)."""
    out: list[Element] = []
    for el in elements:
        if (
            el.type == ElementType.PARAGRAPH
            and el.bbox is not None
            and page_heights.get(el.page_number, 0.0) > 0
            and el.bbox.y0 >= page_heights[el.page_number] * 0.78
            and ((el.font_size is not None and el.font_size <= 9.5) or _FOOTNOTE_MARK.match(el.text))
        ):
            out.append(el.model_copy(update={"type": ElementType.FOOTNOTE, "translatable": True}))
        else:
            out.append(el)
    return out


def detect_references(elements: list[Element]) -> list[Element]:
    """Re-type elements inside a references/bibliography section as REFERENCE."""
    out: list[Element] = []
    in_refs = False
    for el in elements:
        is_heading = el.type == ElementType.HEADING
        if is_heading:
            in_refs = _norm(el.text) in _REFERENCE_HEADINGS
        if in_refs and not is_heading and el.type in (ElementType.PARAGRAPH, ElementType.LIST_ITEM):
            out.append(el.model_copy(update={"type": ElementType.REFERENCE, "translatable": False}))
        else:
            out.append(el)
    return out


def is_caption_text(text: str) -> bool:
    return bool(_CAPTION_RE.match(text.strip()))
