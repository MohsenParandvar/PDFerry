"""Phase-7 optional LAYOUT-PRESERVING TRANSLATION.

PyMuPDF redaction + HTML text placement in original bounding boxes. Uses
extracted per-block font name + font size + line spacing. Attempts per-page
rendering; `insert_htmlbox` auto font shrink; overflow/failure detection;
**fallback to Phase-5 standard reconstruction per page.** Original PDF is copied;
original extraction is NOT mutated. Images + line art are preserved; **image
positions are untouched**. Translated caption/prose can render around original
images but images are not moved.

**What works:** one translated chunk per renderable source element in bbox;
RTL Persian + mixed-direction via WeasyPrint/Story `dir=rtl`; English/LTR;
embedded Vazirmatn; auto-shrink `scale_low`; per-page fallback.
**What does NOT:** perfectly reflow multi-column documents; split/recombine
multi-element chunks; translate inside images; translate tables inside table
bboxes; match original typesetting exactly; keep non-Persian original fonts;
fill vector backgrounds; handle rotated pages perfectly.
"""

from __future__ import annotations

import contextlib
import html
import itertools
import json
import math
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import pymupdf as fitz

from ..config import REPO_ROOT
from ..models import Document
from ..validation.leakage import detect_leakage
from .rtl_spike import apply_digit_policy

FONTS_DIR = REPO_ROOT / "fonts"
VAZIRMATN_REGULAR = FONTS_DIR / "Vazirmatn-Regular.ttf"
VAZIRMATN_BOLD = FONTS_DIR / "Vazirmatn-SemiBold.ttf"

RENDERABLE_TYPES = {"heading", "paragraph", "list_item", "caption", "footnote", "reference"}
BLOCK_PLACEHOLDER_RE = re.compile(r"\[\[(TABLE|FORMULA|CODE|FIGURE)_\d+\]\]")

LAYOUT_REPORT_FILENAME = "layout_report.json"
LAYOUT_INFO_FILENAME = "layout.json"


@dataclass
class BlockLayout:
    element_id: str
    page_number: int
    type: str
    bbox: list[float]
    font_name: str | None = None
    font_size: float | None = None
    line_spacing: float = 1.4  # CSS line-height ratio
    line_spacing_pt: float | None = None  # observed baseline delta in points
    n_lines: int = 1
    n_spans: int = 1
    n_blocks_matched: int = 0
    original_text: str = ""


@dataclass
class LayoutReport:
    document_id: str = ""
    output_path: str = ""
    format: str = "layout-pdf"
    rtl: bool = True
    digit_policy: str = "latin"
    pages_total: int = 0
    pages_layout_rendered: int = 0
    pages_standard_fallback: int = 0
    pages_copied_untranslated: int = 0
    pages_failed_layout: int = 0
    pages_rendered: int = 0
    elements_total: int = 0
    elements_layout_rendered: int = 0
    elements_skipped_nonrenderable: int = 0
    elements_skipped_untranslated: int = 0
    elements_fallback: int = 0
    blocks_with_font_info: int = 0
    blocks_with_line_spacing: int = 0
    images_preserved: int = 0
    images_total: int = 0
    auto_scaled_down: int = 0
    overflow_failed: int = 0
    fallback_pages: list[dict] = field(default_factory=list)
    per_page: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    min_font_scale: float = 0.55
    min_render_font_size: float = 4.0


# --------------------------------------------------------------------- helpers
def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _elements(document_dir: Path) -> list[dict]:
    raw = _load_json(document_dir / "elements.json", {"pages": []})
    pages = raw.get("pages", []) if isinstance(raw, dict) else []
    flat: list[dict] = []
    for p in pages:
        flat.extend(p.get("elements", []))
    return flat


def _bbox_list(raw: Any) -> list[float]:
    """Accept PyMuPDF-style [x0,y0,x1,y1], models BBox dict {x0,y0,x1,y1}, or seq."""
    if raw is None:
        return []
    if isinstance(raw, dict):
        for keys in (("x0", "y0", "x1", "y1"), ("xmin", "ymin", "xmax", "ymax")):
            if all(k in raw for k in keys):
                return [float(raw[k]) for k in keys]
        if all(k in raw for k in ("x0", "y0", "x1", "y1")):
            return [float(raw["x0"]), float(raw["y0"]), float(raw["x1"]), float(raw["y1"])]
        return []
    try:
        vals = list(raw)
    except Exception:
        return []
    return [float(v) for v in vals[:4]] if len(vals) >= 4 else []


def _rect(bbox: list[float] | None, page_rect: fitz.Rect) -> fitz.Rect:
    if not bbox or len(bbox) < 4:
        return page_rect
    x0, y0, x1, y1 = [float(v) for v in bbox[:4]]
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    rect = fitz.Rect(x0, y0, x1, y1)
    if rect.is_empty or rect.is_infinite:
        return page_rect
    return rect & page_rect


def _bbox_area(b: list[float]) -> float:
    if len(b) < 4:
        return 0.0
    return max(0.0, float(b[2]) - float(b[0])) * max(0.0, float(b[3]) - float(b[1]))


def _overlap_area(a: list[float], b: list[float]) -> float:
    if len(a) < 4 or len(b) < 4:
        return 0.0
    x0 = max(float(a[0]), float(b[0]))
    y0 = max(float(a[1]), float(b[1]))
    x1 = min(float(a[2]), float(b[2]))
    y1 = min(float(a[3]), float(b[3]))
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _match_pdf_block(element_bbox: list[float], pdf_blocks: list[dict]) -> tuple[dict | None, int]:
    if not element_bbox:
        return None, 0
    best = None
    best_overlap = 0.0
    matches = 0
    for block in pdf_blocks:
        bbox = [float(v) for v in block.get("bbox", (0, 0, 0, 0))]
        overlap = _overlap_area(element_bbox, bbox)
        if overlap <= 0:
            continue
        matches += 1
        if overlap > best_overlap:
            best_overlap = overlap
            best = block
    return best, matches


def _median(values: list[float]) -> float | None:
    vals = sorted(v for v in values if v > 0 and math.isfinite(v))
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2


def _line_spacing(block: dict | None, font_size: float | None) -> tuple[float, float | None, int]:
    if not block:
        return 1.4, None, 1
    lines = block.get("lines", []) or []
    n_lines = len(lines)
    if n_lines < 2:
        return 1.4, None, max(1, n_lines)
    starts: list[float] = []
    heights: list[float] = []
    for line in lines:
        bbox = line.get("bbox", (0, 0, 0, 0))
        if len(bbox) >= 4:
            starts.append(float(bbox[1]))
            heights.append(float(bbox[3]) - float(bbox[1]))
    starts.sort()
    deltas = [b - a for a, b in itertools.pairwise(starts) if b > a]
    observed = _median(deltas)
    size = font_size or _median(heights) or 11.0
    if observed is None or size <= 0:
        return 1.4, None, n_lines
    ratio = max(1.0, min(3.0, observed / size))
    return round(ratio, 3), round(observed, 3), n_lines


def _font_info(block: dict | None, fallback_size: float | None) -> tuple[str | None, float | None, int]:
    if not block:
        return None, fallback_size, 1
    spans = [
        s
        for line in block.get("lines", []) or []
        for s in line.get("spans", []) or []
        if s.get("text", "").strip()
    ]
    if not spans:
        return None, fallback_size, 1
    font_name = spans[0].get("font")
    sizes = [float(s.get("size", fallback_size or 11.0)) for s in spans]
    return str(font_name) if font_name else None, (_median(sizes) or fallback_size), len(spans)


def extract_layout_info(document_dir: Path, source_pdf: Path, *, document_id: str = "") -> list[BlockLayout]:
    """Extract per-block original font + size + line spacing. Writes nothing itself."""
    document_dir = Path(document_dir)
    source_pdf = Path(source_pdf)
    elements = _elements(document_dir)
    out: list[BlockLayout] = []
    pdf = fitz.open(str(source_pdf))
    try:
        pdf_blocks_by_page: dict[int, list[dict]] = {}
        for i, page in enumerate(pdf, start=1):
            data = page.get_text("dict")
            pdf_blocks_by_page[i] = [b for b in data.get("blocks", []) if b.get("type", 0) == 0]

        for el in elements:
            bbox = _bbox_list(el.get("bbox"))
            page_no = int(el.get("page_number", 1))
            el_id = str(el.get("id") or "")
            fallback_size = float(el.get("font_size") or 11.0)
            fallback_font = el.get("font_name")
            block, n_matches = _match_pdf_block(bbox, pdf_blocks_by_page.get(page_no, []))
            font_name, font_size, n_spans = _font_info(block, fallback_size)
            line_spacing, line_spacing_pt, n_lines = _line_spacing(block, font_size)
            out.append(
                BlockLayout(
                    element_id=el_id,
                    page_number=page_no,
                    type=str(el.get("type") or "paragraph"),
                    bbox=bbox if len(bbox) >= 4 else [0.0, 0.0, 0.0, 0.0],
                    font_name=font_name or (str(fallback_font) if fallback_font else None),
                    font_size=float(font_size or fallback_size or 11.0),
                    line_spacing=line_spacing,
                    line_spacing_pt=line_spacing_pt,
                    n_lines=n_lines,
                    n_spans=n_spans,
                    n_blocks_matched=n_matches,
                    original_text=(el.get("text") or "").strip(),
                )
            )
    finally:
        pdf.close()
    _ = document_id
    return out


# ----------------------------------------------------------------- rendering
def _clean_layout_text(text: str) -> str:
    """Remove placeholders for non-prose preserved in original page; normalize whitespace."""
    text = BLOCK_PLACEHOLDER_RE.sub("", text)
    text = text.replace("\u00a0", " ")
    lines = [ln.strip() for ln in text.strip().splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _html_fragment(text: str, *, kind: str, rtl: bool, digit_policy: str) -> str:
    direction = "rtl" if rtl else "ltr"
    lang = "fa" if rtl else "en"
    text = apply_digit_policy(text, digit_policy)
    text = _clean_layout_text(text)
    if not text:
        return ""
    if kind == "list_item":
        # render a single list item inside its original line/block rect;
        # `<ul><li>` per item would create separate one-item lists + overflow.
        body = html.escape(text).replace("\n", "<br/>")
        return f'<p class="list-item" dir="{direction}"><span class="marker">•</span> {body}</p>'
    paragraphs = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    parts: list[str] = []
    for p in paragraphs or [text]:
        inner = html.escape(p).replace("\n", "<br/>")
        parts.append(f'<p dir="{direction}" lang="{lang}">{inner}</p>')
    return f'<div dir="{direction}" lang="{lang}">{"".join(parts)}</div>'


def _css(font_family: str) -> str:
    regular = VAZIRMATN_REGULAR if VAZIRMATN_REGULAR.exists() else None
    bold = VAZIRMATN_BOLD if VAZIRMATN_BOLD.exists() else None
    font_face = ""
    if regular:
        font_face += (
            '@font-face { font-family: "Vazirmatn"; '
            'src: url("Vazirmatn-Regular.ttf"); font-weight: normal; }\n'
        )
    if bold:
        font_face += (
            '@font-face { font-family: "Vazirmatn"; '
            'src: url("Vazirmatn-SemiBold.ttf"); font-weight: bold; }\n'
        )
    safe_family = (font_family or "Vazirmatn").replace('"', "'")
    return (
        font_face
        + f"""
body, p, div, li {{
  font-family: "{safe_family}", "Vazirmatn", "FreeSans", "DejaVu Sans", "Noto Sans Arabic", sans-serif;
  margin: 0;
  padding: 0;
}}
"""
    )


def _archive() -> Any:
    try:
        return fitz.Archive(str(FONTS_DIR))
    except Exception:
        return None


def _try_insert_htmlbox(
    page: fitz.Page,
    rect: fitz.Rect,
    fragment: str,
    *,
    block: BlockLayout,
    rtl: bool,
    min_font_scale: float,
    font_family: str,
    digit_policy: str = "latin",
) -> tuple[bool, float, float, str | None]:
    if not fragment.strip():
        return True, 1.0, 0.0, None
    if rect.is_empty or rect.width < 4 or rect.height < 4:
        return False, 0.0, 0.0, "rect too small"
    font_size = max(4.0, float(block.font_size or 11.0))
    line_spacing = max(1.0, min(3.0, float(block.line_spacing or 1.4)))
    direction = "rtl" if rtl else "ltr"
    align = "right" if rtl else "left"
    css = (
        _css(font_family)
        + f"""
p, div, li {{
  font-size: {font_size:.3f}pt;
  line-height: {line_spacing:.3f};
  text-align: {align};
  direction: {direction};
  overflow-wrap: break-word;
}}
"""
    )
    archive = _archive()
    kwargs = {"archive": archive} if archive is not None else {}
    try:
        spare_height, scale = page.insert_htmlbox(
            rect,
            fragment,
            css=css,
            scale_low=max(0.05, min(1.0, float(min_font_scale))),
            **kwargs,
        )
    except Exception as exc:
        return False, 0.0, 0.0, f"insert_htmlbox error: {type(exc).__name__}: {exc}"
    spare = float(spare_height)
    scale_f = float(scale)
    if spare < 0:
        return False, scale_f, spare, "overflow: insert_htmlbox returned -1"
    if scale_f < max(0.05, float(min_font_scale)):
        return False, scale_f, spare, f"scale {scale_f:.3f} < min_font_scale {min_font_scale}"
    return True, scale_f, spare, None


def _render_layout_page(
    *,
    source_pdf: Path,
    page_number: int,
    render_items: list[dict],
    rtl: bool,
    digit_policy: str,
    min_font_scale: float,
    font_family: str,
    output_path: Path,
) -> dict:
    """Render one page from a copy; render_items: element_id->{text,kind,bbox,layout}."""
    one = fitz.open()
    src = fitz.open(str(source_pdf))
    try:
        one.insert_pdf(src, from_page=page_number - 1, to_page=page_number - 1)
    finally:
        src.close()
    page = one[0]
    page_rect = page.rect
    rendered_ids: list[str] = []
    failed_ids: list[str] = []
    auto_scaled = 0
    failure_reasons: list[str] = []

    rects: list[fitz.Rect] = []
    fragments: list[str] = []
    blocks: list[BlockLayout] = []
    kinds: list[str] = []

    for item in render_items:
        block = item["block"]
        rect = _rect(block.bbox, page_rect)
        fragment = _html_fragment(
            item["text"], kind=item.get("kind") or block.type, rtl=rtl, digit_policy=digit_policy
        )
        if not fragment.strip():
            rendered_ids.append(block.element_id)  # nothing to render; original placeholder content preserved
            continue
        rects.append(rect)
        fragments.append(fragment)
        blocks.append(block)
        kinds.append(item.get("kind") or block.type)
        _ = kinds

    # redact only text for blocks we will replace; preserve images + line art
    for rect in rects:
        try:
            page.add_redact_annot(rect, fill=None, cross_out=False)
        except Exception as exc:
            failure_reasons.append(f"redact error: {exc}")
    try:
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_REMOVE,
        )
    except Exception as exc:
        failure_reasons.append(f"apply_redactions error: {exc}")

    page_failed = bool(failure_reasons)
    for rect, fragment, block in zip(rects, fragments, blocks, strict=False):
        ok, scale, _spare, err = _try_insert_htmlbox(
            page,
            rect,
            fragment,
            block=block,
            rtl=rtl,
            min_font_scale=min_font_scale,
            font_family=font_family,
            digit_policy=digit_policy,
        )
        if ok:
            rendered_ids.append(block.element_id)
            if scale < 0.999:
                auto_scaled += 1
        else:
            failed_ids.append(block.element_id)
            page_failed = True
            failure_reasons.append(err or "layout fit failed")

    one.save(str(output_path))
    one.close()
    return {
        "page_number": page_number,
        "rendered_ids": rendered_ids,
        "failed_ids": failed_ids,
        "auto_scaled_down": auto_scaled,
        "failure_reasons": failure_reasons,
        "page_failed_layout": page_failed,
    }


def _render_standard_page(
    document_dir: Path,
    page_number: int,
    output_path: Path,
    *,
    rtl: bool = True,
    digit_policy: str = "latin",
    title: str = "",
) -> bool:
    """Render FALLBACK for one page using Phase-5 standard reconstruction."""
    document_dir = Path(document_dir)
    output_path = Path(output_path)
    raw = _load_json(document_dir / "elements.json", {"pages": []})
    pages = raw.get("pages", []) if isinstance(raw, dict) else []
    page_obj = next((p for p in pages if int(p.get("page_number", 0)) == page_number), None)
    if page_obj is None:
        return False

    translated_chunks: list[dict] = _load_json(document_dir / "translated_chunks.json", [])
    page_chunks = [
        c
        for c in translated_chunks
        if int(c.get("page_start", 1)) == page_number
    ]
    placeholders_raw = _load_json(document_dir / "placeholders.json", {})
    translated_tables = _load_json(document_dir / "translated_tables.json", [])

    scratch = Path(tempfile.mkdtemp(prefix="pdferry_layout_fallback_"))
    try:
        (scratch / "elements.json").write_text(
            json.dumps({"pages": [page_obj]}, ensure_ascii=False), encoding="utf-8"
        )
        (scratch / "translated_chunks.json").write_text(
            json.dumps(page_chunks, ensure_ascii=False), encoding="utf-8"
        )
        (scratch / "placeholders.json").write_text(
            json.dumps(placeholders_raw, ensure_ascii=False), encoding="utf-8"
        )
        (scratch / "translated_tables.json").write_text(
            json.dumps(translated_tables, ensure_ascii=False), encoding="utf-8"
        )

        from .render import render_html_document

        html_doc = render_html_document(
            scratch,
            title=title or "PDFerry",
            rtl=rtl,
            digit_policy=digit_policy,
            toc=False,
            page_numbers=False,
            report=None,
        )
        # strip document title to reduce noise in per-page fallback
        html_doc = re.sub(r'<h1 class="doc-title">.*?</h1>', "", html_doc, count=1, flags=re.DOTALL)
        from weasyprint import HTML

        html_file = scratch / "page.html"
        html_file.write_text(html_doc, encoding="utf-8")
        tmp_pdf = scratch / "page.pdf"
        HTML(filename=str(html_file)).write_pdf(str(tmp_pdf))
        generated = fitz.open(str(tmp_pdf))
        try:
            if len(generated) == 0 or len(generated) != 1:
                # overflow or empty: inserting would drop content or break page mapping
                return False
            output_path.parent.mkdir(parents=True, exist_ok=True)
            one = fitz.open()
            try:
                one.insert_pdf(generated, from_page=0, to_page=len(generated) - 1)
                one.save(str(output_path))
            finally:
                one.close()
            return True
        finally:
            generated.close()
    except Exception:
        return False
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _copy_page(source_pdf: Path, page_number: int, output_path: Path) -> None:
    one = fitz.open()
    src = fitz.open(str(source_pdf))
    try:
        one.insert_pdf(src, from_page=page_number - 1, to_page=page_number - 1)
        one.save(str(output_path))
    finally:
        src.close()
        one.close()


def _insert_one_pdf(out_doc: fitz.Document, page_pdf: Path) -> bool:
    if not page_pdf.exists():
        return False
    doc = None
    try:
        doc = fitz.open(str(page_pdf))
        if len(doc) == 0:
            return False
        out_doc.insert_pdf(doc, from_page=0, to_page=0)
        return True
    except Exception:
        return False
    finally:
        if doc is not None:
            with contextlib.suppress(Exception):
                doc.close()


def _renderable_translated_mapping(
    translated_chunks: list[dict], renderable_ids: set[str]
) -> tuple[dict[str, str], list[dict]]:
    """element_id -> translated text; returns (single_element_map, ambiguous_chunks)."""
    mapping: dict[str, str] = {}
    ambiguous: list[dict] = []
    incomplete: set[str] = set()  # split paragraphs with a missing part keep their source
    for chunk in translated_chunks:
        text = (chunk.get("translated_text") or "").strip()
        if not text or detect_leakage(text) or chunk.get("status") == "failed":
            # leaked pipeline text is never mapped onto source elements
            incomplete.update(str(x) for x in chunk.get("element_ids", []))
            continue
        ids = [str(x) for x in chunk.get("element_ids", []) if str(x)]
        relevant = [i for i in ids if i in renderable_ids]
        if not relevant:
            continue
        if (len(ids) == 1 and relevant) or (len(relevant) == 1 and len(ids) == 1):
            prev = mapping.get(relevant[0])
            mapping[relevant[0]] = f"{prev} {text}" if prev else text
        else:
            ambiguous.append(chunk)
    for el_id in incomplete:
        mapping.pop(el_id, None)
    return mapping, ambiguous



def _resolve_rtl(settings: Any | None, rtl: bool | None) -> bool:
    if rtl is not None:
        return rtl
    if settings is None:
        return True
    langs = getattr(settings, "languages", None)
    out_cfg = getattr(settings, "output", None)
    rtl_setting = getattr(out_cfg, "rtl", "auto") if out_cfg else "auto"
    target_code = str(getattr(langs, "target_code", "fa") if langs else "fa")
    target_language = str(getattr(langs, "target", "Persian") if langs else "Persian")
    from .render import _is_rtl as _render_is_rtl

    return _render_is_rtl(rtl_setting, target_code, target_language, None)
def reconstruct_layout_document(
    document_dir: Path,
    *,
    source_pdf: Path,
    document: Document | None = None,
    output_path: Path,
    settings: Any | None = None,
    rtl: bool | None = None,
    digit_policy: str | None = None,
    toc: bool | None = None,  # interface compatibility; layout mode doesn't insert new TOC pages
    page_numbers: bool | None = None,  # interface compatibility; original page numbers/content preserved
    font_family: str | None = None,
    font_path: str | None = None,
    page_size: str | None = None,  # interface compatibility; original page size preserved
    min_font_scale: float = 0.55,
    output_dir: Path | None = None,
    title: str | None = None,
) -> dict:
    """Render LAYOUT-PRESERVING output PDF; per-page standard fallback; report."""
    _ = toc, page_numbers, page_size, title
    document_dir = Path(document_dir)
    source_pdf = Path(source_pdf)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_dir = output_dir or document_dir

    out_cfg = settings.output if settings else None
    rtl_resolved = _resolve_rtl(settings, rtl)
    digit_policy_resolved = digit_policy or (
        getattr(out_cfg, "digit_policy", "latin") if out_cfg else "latin"
    )
    font_family_resolved = font_family or (
        getattr(out_cfg, "font_family", "Vazirmatn") if out_cfg else "Vazirmatn"
    )
    _ = font_path  # original Persian-capable Vazirmatn bundled; `font_path` reserved for future embedding

    elements = _elements(document_dir)
    elements_by_id = {str(e.get("id")): e for e in elements if e.get("id")}
    renderable_ids = {eid for eid, e in elements_by_id.items() if str(e.get("type")) in RENDERABLE_TYPES}
    translated_chunks: list[dict] = _load_json(document_dir / "translated_chunks.json", [])
    translation_map, ambiguous_chunks = _renderable_translated_mapping(translated_chunks, renderable_ids)

    # per-block layout info; SEPARATE artifact; source elements immutable
    layout_blocks = extract_layout_info(document_dir, source_pdf, document_id=document_dir.name)
    layout_by_id = {b.element_id: b for b in layout_blocks}
    layout_path = document_dir / LAYOUT_INFO_FILENAME
    layout_path.write_text(
        json.dumps([asdict(b) for b in layout_blocks], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report = LayoutReport(
        document_id=document.document_id if document else document_dir.name,
        output_path=str(output_path),
        format="layout-pdf",
        rtl=rtl_resolved,
        digit_policy=digit_policy_resolved,
        elements_total=len(elements),
        min_font_scale=min_font_scale,
    )
    report.images_total = sum(1 for e in elements if e.get("type") == "figure" and e.get("image_path"))
    report.blocks_with_font_info = sum(1 for b in layout_blocks if b.font_name and b.font_size)
    report.blocks_with_line_spacing = sum(
        1 for b in layout_blocks if b.line_spacing_pt is not None or b.n_lines >= 1
    )
    report.elements_skipped_nonrenderable = len(elements) - len(renderable_ids)

    src_doc = fitz.open(str(source_pdf))
    pages_total = len(src_doc)
    src_doc.close()
    report.pages_total = pages_total

    # which renderable elements have no usable translation?
    renderable_with_translation = set(translation_map)
    renderable_without_translation = renderable_ids - renderable_with_translation
    report.elements_skipped_untranslated = len(renderable_without_translation)
    report.elements_skipped_untranslated += sum(
        1 for e in renderable_ids if e in translation_map and not translation_map[e].strip()
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="pdferry_layout_"))
    out_doc = fitz.open()
    save_ok = False
    tmp_out = output_path.with_suffix(output_path.suffix + ".tmp")
    try:
        for page_number in range(1, pages_total + 1):
            page_status = {"page_number": page_number, "mode": "", "reasons": []}
            try:
                page_elements = [e for e in elements if int(e.get("page_number", 1)) == page_number]
                page_renderable = [e for e in page_elements if str(e.get("id")) in renderable_ids]
                page_renderable_with_translation = [
                    e for e in page_renderable if str(e.get("id")) in translation_map
                ]

                # ambiguous chunks intersecting this page force standard fallback
                page_ambiguous = []
                for chunk in ambiguous_chunks:
                    try:
                        ps = int(chunk.get("page_start", 1))
                        pe = int(chunk.get("page_end", ps))
                    except Exception:
                        ps = pe = page_number
                    if ps <= page_number <= pe:
                        page_ambiguous.append(chunk)

                # no renderable translation on page: copy original; images + untranslated preserved
                if not page_renderable_with_translation and not page_ambiguous:
                    page_tmp = tmp_root / f"page_{page_number}.pdf"
                    _copy_page(source_pdf, page_number, page_tmp)
                    inserted = _insert_one_pdf(out_doc, page_tmp)
                    if not inserted:
                        page_status["reasons"].append("failed to insert original copied page")
                        report.notes.append(f"page {page_number}: insert failed (copied_original)")
                    else:
                        report.pages_copied_untranslated += 1
                    report.pages_rendered += 1
                    page_status["mode"] = "copied_original"
                    report.per_page.append(page_status)
                    continue

                # can render layout only if EVERY renderable element with translation on page can map,
                # and no renderable element is missing translation + no ambiguous multi-element chunks.
                renderable_on_page_ids = {str(e.get("id")) for e in page_renderable}
                missing_on_page = renderable_on_page_ids - set(translation_map)
                can_layout = not page_ambiguous and not missing_on_page

                render_items: list[dict] = []
                if can_layout:
                    for e in page_renderable_with_translation:
                        eid = str(e.get("id"))
                        block = layout_by_id.get(eid) or BlockLayout(
                            element_id=eid,
                            page_number=page_number,
                            type=str(e.get("type") or "paragraph"),
                            bbox=_bbox_list(e.get("bbox")) or [0.0, 0.0, 0.0, 0.0],
                            font_name=e.get("font_name"),
                            font_size=float(e.get("font_size") or 11.0),
                        )
                        render_items.append(
                            {
                                "block": block,
                                "text": translation_map[eid],
                                "kind": str(e.get("type") or block.type),
                            }
                        )

                page_tmp = tmp_root / f"page_{page_number}.pdf"
                layout_attempted = can_layout and bool(render_items)
                if layout_attempted:
                    layout_result = _render_layout_page(
                        source_pdf=source_pdf,
                        page_number=page_number,
                        render_items=render_items,
                        rtl=rtl_resolved,
                        digit_policy=digit_policy_resolved,
                        min_font_scale=min_font_scale,
                        font_family=font_family_resolved,
                        output_path=page_tmp,
                    )
                    rendered_ok = (
                        len(layout_result["failed_ids"]) == 0 and not layout_result["page_failed_layout"]
                    )
                    report.auto_scaled_down += int(layout_result["auto_scaled_down"])
                    if rendered_ok:
                        inserted = _insert_one_pdf(out_doc, page_tmp)
                        if inserted:
                            report.pages_layout_rendered += 1
                            report.pages_rendered += 1
                            report.elements_layout_rendered += len(render_items)
                            page_status["mode"] = "layout_preserved"
                            page_status["rendered_ids"] = layout_result["rendered_ids"]
                            page_status["auto_scaled_down"] = layout_result["auto_scaled_down"]
                            report.per_page.append(page_status)
                            continue
                        page_status["reasons"].append("layout rendered but insert failed")
                        report.notes.append(f"page {page_number}: layout insert failed")
                    page_status["reasons"].extend(layout_result["failure_reasons"][:10])  # type: ignore[union-attr]
                    page_status["failed_ids"] = layout_result["failed_ids"]
                    report.overflow_failed += len(layout_result["failed_ids"])
                    page_tmp.unlink(missing_ok=True)
                    report.pages_failed_layout += 1
                else:
                    reasons = []
                    if page_ambiguous:
                        reasons.append(
                            f"{len(page_ambiguous)} multi-element chunk(s); cannot map per element"
                        )
                    if missing_on_page:
                        reasons.append(
                            f"{len(missing_on_page)} renderable element(s) without single-element translation"
                        )
                    if not render_items:
                        reasons.append("no renderable items")
                    page_status["reasons"].extend(reasons)  # type: ignore[union-attr]

                # ---------------- per-page FALLBACK to standard reconstruction ----------------
                fallback_tmp = tmp_root / f"page_{page_number}_fallback.pdf"
                ok = _render_standard_page(
                    document_dir,
                    page_number,
                    fallback_tmp,
                    rtl=rtl_resolved,
                    digit_policy=digit_policy_resolved,
                    title=document.metadata.title if document and document.metadata.title else "PDFerry",
                )
                inserted = ok and _insert_one_pdf(out_doc, fallback_tmp)
                if inserted:
                    report.pages_standard_fallback += 1
                    report.pages_rendered += 1
                    report.elements_fallback += len(page_renderable)
                    page_status["mode"] = "standard_fallback"
                else:
                    # last resort: original page unchanged + recorded; never silently drop
                    copy_tmp = tmp_root / f"page_{page_number}_copy.pdf"
                    _copy_page(source_pdf, page_number, copy_tmp)
                    copied = _insert_one_pdf(out_doc, copy_tmp)
                    if not copied:
                        page_status["reasons"].append(
                            "standard render failed and original copy insert failed"
                        )
                        report.notes.append(f"page {page_number}: original copy insert failed")
                    report.pages_rendered += 1
                    # requested fallback; original copy last resort recorded
                    report.pages_standard_fallback += 1
                    page_status["mode"] = "standard_fallback_original_copy"
                    page_status["reasons"].append("standard render failed; original page inserted")  # type: ignore[union-attr]
                reasons_list = page_status.get("reasons", [])
                report.fallback_pages.append(
                    {
                        "page_number": page_number,
                        "reasons": reasons_list,
                        "fallback": page_status["mode"],
                    }
                )
                report.per_page.append(page_status)
            except Exception as exc:
                # per-page render must not abort the whole document
                page_status.setdefault("reasons", []).append(f"page render error: {exc}")
                report.notes.append(f"page {page_number}: render error: {exc}")
                try:
                    copy_tmp = tmp_root / f"page_{page_number}_error_copy.pdf"
                    _copy_page(source_pdf, page_number, copy_tmp)
                    copied = _insert_one_pdf(out_doc, copy_tmp)
                    if copied:
                        report.pages_standard_fallback += 1
                    else:
                        report.notes.append(f"page {page_number}: error fallback insert failed")
                except Exception as copy_exc:
                    report.notes.append(f"page {page_number}: copy fallback failed: {copy_exc}")
                report.pages_rendered += 1
                page_status["mode"] = "standard_fallback_original_copy"
                report.per_page.append(page_status)
                report.fallback_pages.append(
                    {
                        "page_number": page_number,
                        "reasons": page_status.get("reasons", []),
                        "fallback": page_status["mode"],
                    }
                )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(tmp_out))
        save_ok = True
    finally:
        out_doc.close()
        shutil.rmtree(tmp_root, ignore_errors=True)
        if save_ok:
            tmp_out.replace(output_path)
        else:
            tmp_out.unlink(missing_ok=True)

    # images preservation check (source image count vs output image count, best-effort)
    try:
        check = fitz.open(str(output_path))
        report.images_preserved = 0
        for p in check:
            report.images_preserved += len(p.get_images())
        check.close()
    except Exception:
        pass

    report_dict = asdict(report)
    report_dict["layout_info_path"] = str(layout_path)
    report_path = Path(output_dir) / LAYOUT_REPORT_FILENAME
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    report_dict["layout_report_path"] = str(report_path)
    return report_dict
