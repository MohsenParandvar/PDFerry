"""Phase-5 Reconstruction: translated chunks + immutable elements + placeholders
+ translated tables -> HTML (RTL/LTR) -> WeasyPrint PDF; Markdown + DOCX
fallbacks; TOC; page numbers; digit policy; images + captions; footnotes;
headings; paragraphs; lists; tables.

Original extracted elements are NOT mutated. Translation versions are read-only.
Placeholders restored. Nothing silently dropped; untranslated chunks rendered
from source + marked; per-document `build_report.json`.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..config import REPO_ROOT
from ..models import Document
from ..validation.leakage import detect_leakage
from .rtl_spike import apply_digit_policy

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

_PLACEHOLDER_RE = re.compile(r"\[\[(TABLE|FORMULA|CODE|FIGURE)_(\d+)\]\]")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL_TRAILING_PUNCT = ".,;:!?)]}'\"»“”‘’"

_LIST_LINE_RE = re.compile(
    r"^[ \t]*(?:(?P<bullet>[-*+•])\s+"
    r"|(?P<num>(?:\d+|[۰-۹]+))(?P<num_delim>[.)\-])\s+"
    r"|(?P<alpha>[a-zA-Z])[.)]\s+)"
    r"(?P<rest>.*)$"
)

RTL_LANGUAGES = {"fa", "farsi", "persian", "ar", "arabic", "he", "hebrew", "ur", "ps", "fa-ir", "fa_ir"}


@dataclass
class BuildReport:
    document_id: str = ""
    output_path: str = ""
    format: str = "pdf"
    rtl: bool = True
    digit_policy: str = "latin"
    chunks_total: int = 0
    chunks_rendered: int = 0
    chunks_untranslated: int = 0
    chunks_needs_review: int = 0
    headings: int = 0
    paragraphs: int = 0
    lists: int = 0
    list_items: int = 0
    footnotes: int = 0
    figures_rendered: int = 0
    figures_missing_image: int = 0
    captions_rendered: int = 0
    tables_rendered: int = 0
    tables_translated_used: int = 0
    formulas_rendered: int = 0
    code_blocks_rendered: int = 0
    placeholders_restored: int = 0
    placeholders_unresolved: int = 0
    toc_entries: int = 0
    page_numbers: bool = True
    toc: bool = True
    page_count: int = 0
    validation_report_present: bool = False
    validation_chunks_needs_review: int = 0
    translations_sanitized: int = 0  # translations dropped (leaked pipeline text / failed)
    structure_issues: list[str] = field(default_factory=list)  # IR integrity report
    structure_errors: int = 0  # fatal structure issues; CLI build exits non-zero
    html_path: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class RenderContext:
    document_dir: Path
    elements_by_id: dict[str, dict]
    placeholder_map: dict[str, str]
    translated_tables: dict[str, dict]
    translated_by_element: dict[str, str]
    caption_el_by_for: dict[str, str]  # figure_id -> caption element id
    rtl: bool
    digit_policy: str = "latin"
    report: BuildReport | None = None
    document_id: str = ""

    def convert_digits(self, text: str) -> str:
        return apply_digit_policy(text, self.digit_policy)


# --------------------------------------------------------------------- io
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


def _load_translated_chunks(
    document_dir: Path, report: BuildReport | None = None
) -> list[dict]:
    """Load translated chunks with the content safety gate applied.

    A translation that contains internal pipeline/validation text (JSON
    scaffolding, retry prompts, validation errors) is dropped and the chunk
    renders from its source instead. `failed` chunks never render stored text.
    This guarantees that validation/ retry text can never appear in output,
    even for data produced before the response gate existed.
    """
    chunks = _load_json(document_dir / "translated_chunks.json", [])
    if not isinstance(chunks, list):
        return []
    for c in chunks:
        if not isinstance(c, dict):
            continue
        text = c.get("translated_text")
        marker = detect_leakage(text) if text else None
        if marker:
            c["translated_text"] = None
            if report:
                report.translations_sanitized += 1
                report.notes.append(
                    f"dropped leaked translation (chunk {c.get('chunk_id', '?')}, marker={marker})"
                )
        if c.get("status") == "failed" and c.get("translated_text"):
            # a failed translation stays failed: render the source, not stale text
            c["translated_text"] = None
            if report:
                report.translations_sanitized += 1
    return chunks


def _sanitize_translated_tables(
    translated_tables: dict[str, dict], report: BuildReport | None = None
) -> dict[str, dict]:
    """Drop translated tables whose cells contain leaked pipeline text."""
    clean: dict[str, dict] = {}
    for el_id, entry in translated_tables.items():
        table = entry.get("translated") or {}
        leaked = False
        for row in table.get("rows", []) or []:
            for cell in row.get("cells", []) or []:
                if detect_leakage(str(cell.get("text", "") or "")):
                    leaked = True
                    break
            if leaked:
                break
        if leaked:
            if report:
                report.translations_sanitized += 1
                report.notes.append(f"dropped leaked translated table (element {el_id})")
            continue
        clean[el_id] = entry
    return clean


# --------------------------------------------------------------------- inline
def _render_inline(raw: str, ctx: RenderContext) -> str:
    if not raw:
        return ""
    out: list[str] = []
    pos = 0
    pattern = re.compile(_URL_RE.pattern + "|" + _EMAIL_RE.pattern, re.IGNORECASE)
    for m in pattern.finditer(raw):
        if m.start() > pos:
            out.append(html.escape(ctx.convert_digits(raw[pos : m.start()])))
        token = m.group(0)
        if _EMAIL_RE.fullmatch(token):
            out.append(
                f'<a class="email" dir="ltr" href="mailto:{html.escape(token)}">{html.escape(token)}</a>'
            )
        else:
            url_core = token.rstrip(_URL_TRAILING_PUNCT)
            suffix = token[len(url_core) :]
            href = url_core if url_core.lower().startswith(("http://", "https://")) else f"https://{url_core}"
            out.append(
                f'<a class="url" dir="ltr" href="{html.escape(href)}">'
                f'<span dir="ltr">{html.escape(url_core)}</span></a>'
            )
            if suffix:
                out.append(html.escape(suffix))
        pos = m.end()
    if pos < len(raw):
        out.append(html.escape(ctx.convert_digits(raw[pos:])))
    return "".join(out)


def _split_paragraphs(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    return [p for p in re.split(r"\n\s*\n", stripped) if p.strip()]


def _looks_like_list(text: str) -> bool:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return False
    matches = sum(1 for ln in lines if _LIST_LINE_RE.match(ln))
    return matches > 0 and matches >= max(1, len(lines) - 1)


def _render_list(text: str, ctx: RenderContext, ordered_hint: bool | None = None) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    items: list[str] = []
    ordered: bool | None = ordered_hint
    for ln in lines:
        m = _LIST_LINE_RE.match(ln)
        if m:
            rest = m.group("rest")
            # Chunking normalizes every list marker to "- "; recover an original
            # numeric/alpha marker so ordered lists render as <ol> and the
            # number is not duplicated inside the <li>.
            inner = _LIST_LINE_RE.match(rest)
            if inner and (inner.group("num") or inner.group("alpha")):
                rest = inner.group("rest")
                if ordered is None:
                    ordered = True
            elif inner and inner.group("bullet") and m.group("bullet"):
                # "- - item": duplicated bullet from chunker normalization
                rest = inner.group("rest")
            elif ordered is None:
                ordered = bool(m.group("num") or m.group("alpha"))
            items.append(rest)
            if ctx.report:
                ctx.report.list_items += 1
        elif items:
            items[-1] += "\n" + ln.strip()
        else:
            items.append(ln.strip())
    if not items:
        return _render_paragraph(text, ctx)
    tag = "ol" if ordered else "ul"
    if ctx.report:
        ctx.report.lists += 1
    inner = "\n".join(f"<li>{_render_inline(item, ctx)}</li>" for item in items)
    dir_attr = ' dir="rtl"' if ctx.rtl else ' dir="ltr"'
    return f"<{tag}{dir_attr}>{inner}</{tag}>"


def _render_paragraph(
    text: str, ctx: RenderContext, *, css_class: str | None = None, extra_attrs: str = ""
) -> str:
    body = _render_inline(text.strip(), ctx).replace("\n", "<br/>")
    cls = f' class="{css_class}"' if css_class else ""
    # a Latin-only line (signature, company) in an RTL paragraph gets mirrored brackets
    rtl = ctx.rtl and bool(re.search(r"[\u0590-\u08ff]", text))
    dir_attr = ' dir="rtl"' if rtl else ' dir="ltr"'
    if ctx.report:
        ctx.report.paragraphs += 1
    return f"<p{cls}{dir_attr}{extra_attrs}>{body}</p>"


def _render_text(text: str, ctx: RenderContext, *, kind: str = "prose", css_class: str | None = None) -> str:
    blocks = _split_paragraphs(text)
    parts: list[str] = []
    for block in blocks:
        if kind == "list" or _looks_like_list(block):
            parts.append(_render_list(block, ctx))
        else:
            parts.append(_render_paragraph(block, ctx, css_class=css_class))
    return "\n".join(parts)


# ------------------------------------------------------------------ images
def _safe_css_token(value: str, *, default: str, allow_spaces: bool = False) -> str:
    raw = str(value or "").strip()
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    if allow_spaces:
        allowed.add(" ")
    cleaned = "".join(ch for ch in raw if ch in allowed).strip()
    return cleaned or default


def _resolve_local_image(image_path: str, document_dir: Path) -> Path | None:
    raw = str(image_path).strip()
    if not raw:
        return None
    # block URL-like sources; only local file paths are allowed
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw):
        return None
    p = Path(raw)
    candidates = [p, document_dir / p, document_dir.parent / p, REPO_ROOT / p]
    for c in candidates:
        try:
            resolved = c.resolve()
            if resolved.exists() and resolved.is_file():
                return resolved
        except Exception:
            continue
    return None


def _img_src(image_path: str, document_dir: Path) -> str:
    resolved = _resolve_local_image(image_path, document_dir)
    if resolved is not None:
        return resolved.as_uri()
    # missing/unsafe: do not emit raw filesystem paths into HTML
    return ""


def _image_exists(image_path: str, document_dir: Path) -> bool:
    return _resolve_local_image(image_path, document_dir) is not None


def _safe_url_fetcher(url: str, *args, **kwargs):
    if not (str(url).startswith("file:") or str(url).startswith("data:")):
        raise ValueError(f"blocked external URL: {url!r}")
    try:
        from weasyprint.urls import default_url_fetcher as _default  # type: ignore[attr-defined]

        return _default(url, *args, **kwargs)
    except Exception:
        pass
    try:
        from weasyprint import default_url_fetcher as _default  # type: ignore[attr-defined]

        return _default(url, *args, **kwargs)
    except Exception:
        pass
    try:
        from weasyprint import URLFetcher  # type: ignore[attr-defined]
    except Exception:
        from weasyprint.urls import URLFetcher  # type: ignore[attr-defined]

    return URLFetcher().fetch(url)


def _render_figure(el: dict, ctx: RenderContext) -> str:
    el_id = el.get("id", "")
    image_path = el.get("image_path") or ""
    caption_id = ctx.caption_el_by_for.get(el_id)
    caption = ""
    if caption_id:
        caption = ctx.translated_by_element.get(caption_id) or ""
    if not caption:
        caption = el.get("caption") or ""
    if not caption and caption_id:
        cap_el = ctx.elements_by_id.get(caption_id, {})
        caption = cap_el.get("text") or ""

    inner: list[str] = []
    if image_path:
        src = _img_src(image_path, ctx.document_dir)
        alt = html.escape(str(el.get("caption") or caption or ""))
        if src:
            inner.append(f'<img src="{src}" alt="{alt}">')
            if ctx.report:
                ctx.report.figures_rendered += 1
        else:
            if ctx.report:
                ctx.report.figures_missing_image += 1
            inner.append('<span class="no-image">[image not available]</span>')
    else:
        if ctx.report:
            ctx.report.figures_missing_image += 1
        inner.append('<span class="no-image">[image not extracted]</span>')
    if caption:
        inner.append(f"<figcaption>{_render_inline(str(caption), ctx)}</figcaption>")
        if ctx.report:
            ctx.report.captions_rendered += 1
    dir_attr = ' dir="rtl"' if ctx.rtl else ' dir="ltr"'
    return f"<figure{dir_attr}>" + "\n".join(inner) + "</figure>"


def _render_table(el: dict, ctx: RenderContext) -> str:
    el_id = el.get("id", "")
    translated_entry = ctx.translated_tables.get(el_id, {})
    table_data = translated_entry.get("translated") or el.get("table")
    if not table_data:
        return _render_paragraph(el.get("text") or "[table]", ctx)
    rows = table_data.get("rows", [])
    has_header = bool(table_data.get("has_header_row")) or any(
        any(c.get("is_header") for c in r.get("cells", [])) for r in rows[:1]
    )
    n_cols = int(table_data.get("n_cols") or max((len(r.get("cells", [])) for r in rows), default=0))
    caption = table_data.get("caption") or el.get("caption") or ""
    dir_attr = ' dir="rtl"' if ctx.rtl else ' dir="ltr"'
    parts: list[str] = [f'<table{dir_attr} class="rendered-table">']
    if caption:
        parts.append(f"<caption>{_render_inline(str(caption), ctx)}</caption>")
    if n_cols:
        parts.append("<colgroup>" + "".join("<col>" for _ in range(n_cols)) + "</colgroup>")
    rendered_rows: list[str] = []
    for r_idx, row in enumerate(rows):
        cells_html: list[str] = []
        for cell in row.get("cells", []):
            text = str(cell.get("text", ""))
            is_header = bool(cell.get("is_header")) or (has_header and r_idx == 0)
            tag = "th" if is_header else "td"
            attrs = ""
            if cell.get("colspan", 1) not in (1, None):
                attrs += f' colspan="{int(cell["colspan"])}"'
            if cell.get("rowspan", 1) not in (1, None):
                attrs += f' rowspan="{int(cell["rowspan"])}"'
            cells_html.append(f"<{tag}{attrs}>{_render_inline(text, ctx)}</{tag}>")
        rendered_rows.append("<tr>" + "".join(cells_html) + "</tr>")
    if has_header and rendered_rows:
        parts.append("<thead>" + rendered_rows[0] + "</thead>")
        rest = rendered_rows[1:]
    else:
        rest = rendered_rows
    parts.append("<tbody>" + "\n".join(rest) + "</tbody>")
    parts.append("</table>")
    if ctx.report:
        ctx.report.tables_rendered += 1
        if el_id in ctx.translated_tables:
            ctx.report.tables_translated_used += 1
    return "\n".join(parts)


def _render_formula(el: dict, ctx: RenderContext) -> str:
    if ctx.report:
        ctx.report.formulas_rendered += 1
    body = html.escape(el.get("text") or "")
    return f'<div class="formula" dir="ltr">{body}</div>'


def _render_code(el: dict, ctx: RenderContext) -> str:
    if ctx.report:
        ctx.report.code_blocks_rendered += 1
    body = html.escape(el.get("text") or "")
    return f'<pre class="code-block" dir="ltr"><code>{body}</code></pre>'


def _render_placeholder(token: str, ctx: RenderContext) -> str:
    m = _PLACEHOLDER_RE.fullmatch(token.strip())
    if not m:
        if ctx.report:
            ctx.report.placeholders_unresolved += 1
        return f"<code>{html.escape(token)}</code>"
    kind = m.group(1)
    element_id = ctx.placeholder_map.get(token)
    if not element_id:
        if ctx.report:
            ctx.report.placeholders_unresolved += 1
        return f"<code>{html.escape(token)}</code>"
    el = ctx.elements_by_id.get(element_id) or {"id": element_id}
    if ctx.report:
        ctx.report.placeholders_restored += 1
    if kind == "TABLE":
        return _render_table(el, ctx)
    if kind == "FIGURE":
        return _render_figure(el, ctx)
    if kind == "FORMULA":
        return _render_formula(el, ctx)
    if kind == "CODE":
        return _render_code(el, ctx)
    return html.escape(token)


def _render_with_placeholders(text: str, ctx: RenderContext, *, kind: str = "prose") -> str:
    matches = list(_PLACEHOLDER_RE.finditer(text))
    if not matches:
        return _render_text(text, ctx, kind=kind)
    output: list[str] = []
    pos = 0
    for m in matches:
        before = text[pos : m.start()]
        if before.strip():
            output.append(_render_text(before, ctx))
        output.append(_render_placeholder(m.group(0), ctx))
        pos = m.end()
    after = text[pos:]
    if after.strip():
        output.append(_render_text(after, ctx))
    return "\n".join(output)


# ------------------------------------------------------------------ chunks
def _chunk_element(chunk: dict, ctx: RenderContext) -> dict | None:
    for el_id in chunk.get("element_ids", []):
        el = ctx.elements_by_id.get(el_id)
        if el:
            return el
    return None


def _render_chunk(chunk: dict, ctx: RenderContext, *, heading_seq: list[int]) -> tuple[str, dict | None]:
    kind = chunk.get("kind", "prose")
    raw_source = chunk.get("source_text") or ""
    translation = (chunk.get("translated_text") or "").strip()
    has_translation = bool(translation)
    text = translation or raw_source
    first_el = _chunk_element(chunk, ctx)
    el_type = (first_el or {}).get("type", "")

    cls_parts = []
    if not has_translation:
        cls_parts.append("untranslated")
        if ctx.report:
            ctx.report.chunks_untranslated += 1
    if chunk.get("status") == "needs_review":
        cls_parts.append("needs-review")
        if ctx.report:
            ctx.report.chunks_needs_review += 1
    extra_class = " ".join(cls_parts)

    if kind == "heading":
        heading_seq[0] += 1
        h_id = f"h{heading_seq[0]}"
        level = 1
        if first_el and first_el.get("type") == "heading":
            level = min(4, max(1, int(first_el.get("level") or 1)))
        rendered_text = _render_inline(text.strip(), ctx)
        tag = f"h{level}"
        if ctx.report:
            ctx.report.headings += 1
        cls_attr = f' class="{extra_class}"' if extra_class else ""
        dir_attr = ' dir="rtl"' if ctx.rtl else ' dir="ltr"'
        html_out = f'<{tag} id="{h_id}"{cls_attr}{dir_attr}>{rendered_text}</{tag}>'
        toc = {"id": h_id, "title": rendered_text, "level": level}
        return html_out, toc

    if kind == "list":
        # honor the IR `ordered` flag (Phase 2) so numbered lists render <ol>
        ordered_hint = None
        if first_el and first_el.get("ordered") is not None:
            ordered_hint = bool(first_el.get("ordered"))
        rendered = _render_list(text, ctx, ordered_hint=ordered_hint)
    elif el_type == "footnote":
        inner = _render_with_placeholders(text, ctx)
        rendered = f'<aside class="footnote" role="doc-footnote">{inner}</aside>'
        if ctx.report:
            ctx.report.footnotes += 1
    elif el_type == "caption":
        rendered = _render_paragraph(text, ctx, css_class="caption")
        if ctx.report:
            ctx.report.captions_rendered += 1
    elif el_type == "reference":
        rendered = _render_paragraph(text, ctx, css_class="reference")
    else:
        rendered = _render_with_placeholders(text, ctx)

    if extra_class:
        rendered = f'<div class="{extra_class}">{rendered}</div>'
    return rendered, None


def _render_toc(entries: list[dict], ctx: RenderContext) -> str:
    title = ctx.convert_digits("فهرست مطالب" if ctx.rtl else "Contents")
    items: list[str] = []
    for e in entries:
        lvl = min(4, max(1, int(e.get("level", 1))))
        items.append(f'<li class="level-{lvl}"><a href="#{html.escape(str(e["id"]))}">{e["title"]}</a></li>')
    if ctx.report:
        ctx.report.toc_entries = len(entries)
    dir_attr = ' dir="rtl"' if ctx.rtl else ' dir="ltr"'
    if not items:
        empty_msg = ctx.convert_digits("بدون عنوان" if ctx.rtl else "No headings")
        body = f'<p class="toc-empty">{html.escape(empty_msg)}</p>'
    else:
        body = f"<ol>{''.join(items)}</ol>"
    return f'<nav class="toc"{dir_attr}><h1>{html.escape(title)}</h1>{body}</nav>'


# --------------------------------------------------------------------- HTML
def render_html_document(
    document_dir: Path,
    *,
    document: Document | None = None,
    title: str | None = None,
    rtl: bool = True,
    digit_policy: str = "latin",
    font_family: str = "Vazirmatn",
    font_path: str | None = None,
    page_size: str = "A4",
    toc: bool = True,
    page_numbers: bool = True,
    target_language: str = "Persian",
    target_code: str = "fa",
    report: BuildReport | None = None,
) -> str:
    document_dir = Path(document_dir)
    elements = _elements(document_dir)
    elements_by_id = {e.get("id", ""): e for e in elements if e.get("id")}

    translated_chunks: list[dict] = _load_translated_chunks(document_dir, report)
    placeholders_raw = _load_json(document_dir / "placeholders.json", {})
    placeholder_list = placeholders_raw.get("placeholders", []) if isinstance(placeholders_raw, dict) else []
    placeholder_map = {p.get("token"): p.get("element_id") for p in placeholder_list if p.get("token")}
    translated_tables_list: list[dict] = _load_json(document_dir / "translated_tables.json", [])
    translated_tables = _sanitize_translated_tables(
        {t.get("element_id"): t for t in translated_tables_list if t.get("element_id")}, report
    )

    translated_by_element: dict[str, str] = {}
    for c in translated_chunks:
        t = (c.get("translated_text") or "").strip()
        if not t:
            continue
        ids = c.get("element_ids", [])
        # only a single-element chunk owns its text; mapping a whole multi-element
        # chunk translation onto every element would corrupt captions and refs
        if len(ids) != 1:
            continue
        el_id = str(ids[0])
        prev = translated_by_element.get(el_id)
        translated_by_element[el_id] = f"{prev} {t}" if prev else t

    caption_el_by_for: dict[str, str] = {}
    for e in elements:
        if e.get("type") == "caption" and e.get("caption_for"):
            caption_el_by_for[str(e["caption_for"])] = str(e["id"])

    ctx = RenderContext(
        document_dir=document_dir,
        elements_by_id=elements_by_id,
        placeholder_map=placeholder_map,
        translated_tables=translated_tables,
        translated_by_element=translated_by_element,
        caption_el_by_for=caption_el_by_for,
        rtl=rtl,
        digit_policy=digit_policy,
        report=report,
        document_id=document.document_id if document else document_dir.name,
    )

    body_parts: list[str] = []
    toc_entries: list[dict] = []
    heading_seq = [0]
    for chunk in translated_chunks:
        rendered, toc_entry = _render_chunk(chunk, ctx, heading_seq=heading_seq)
        if rendered.strip():
            body_parts.append(rendered)
        if toc_entry:
            toc_entries.append(toc_entry)
        if ctx.report:
            ctx.report.chunks_rendered += 1
    if ctx.report:
        ctx.report.chunks_total = len(translated_chunks)

    # --- CSS ---
    css = (TEMPLATES_DIR / "print.css").read_text(encoding="utf-8")
    safe_page_size = _safe_css_token(page_size, default="A4", allow_spaces=True)
    safe_family = _safe_css_token(font_family or "Vazirmatn", default="Vazirmatn", allow_spaces=True)
    if font_path:
        regular = Path(font_path).resolve()
        if not regular.exists():
            if ctx.report:
                ctx.report.notes.append(f"font_path not found: {font_path}; using fallback fonts")
            regular = REPO_ROOT / "fonts" / "Vazirmatn-Regular.ttf"
    else:
        regular = REPO_ROOT / "fonts" / "Vazirmatn-Regular.ttf"
    bold = REPO_ROOT / "fonts" / "Vazirmatn-SemiBold.ttf"
    regular_uri = regular.resolve().as_uri() if regular.exists() else ""
    bold_uri = bold.resolve().as_uri() if bold.exists() else regular_uri
    counter_style = "persian" if digit_policy == "persian" else "decimal"
    if page_numbers:
        page_number_rules = (
            "@bottom-center {\n"
            f"    content: counter(page, {counter_style});\n"
            f'    font-family: "{safe_family}", "DejaVu Sans", "FreeSans", sans-serif;\n'
            "    font-size: 9pt;\n"
            "    color: #444;\n"
            "  }"
        )
    else:
        page_number_rules = ""

    # If no embedded font file, drop @font-face blocks so WeasyPrint uses fallbacks.
    if regular_uri:
        regular_uri_repl = regular_uri
        bold_uri_repl = bold_uri
    else:
        regular_uri_repl = ""
        bold_uri_repl = ""

    css = (
        css.replace("@@FONT_REGULAR_URI@@", regular_uri_repl)
        .replace("@@FONT_BOLD_URI@@", bold_uri_repl)
        .replace("@@FONT_FAMILY@@", f'"{safe_family}"')
        .replace("@@PAGE_SIZE@@", safe_page_size)
        .replace("@@COUNTER_STYLE@@", counter_style)
        .replace("@@PAGE_NUMBER_RULES@@", page_number_rules)
        .replace("@@DIR@@", "rtl" if rtl else "ltr")
        .replace("@@LANG@@", target_code)
    )

    if not regular_uri:
        # remove @font-face blocks entirely
        css = re.sub(r"@font-face\s*\{[^}]*\}", "", css)

    doc_title = title
    if not doc_title and document and document.metadata.title:
        doc_title = document.metadata.title
    doc_title = doc_title or "PDFerry"
    doc_title = ctx.convert_digits(str(doc_title))
    template = (TEMPLATES_DIR / "document.html").read_text(encoding="utf-8")
    toc_html = _render_toc(toc_entries, ctx) if toc else ""
    html_doc = (
        template.replace("@@DIR@@", "rtl" if rtl else "ltr")
        .replace("@@LANG@@", target_code)
        .replace("@@TITLE_ESC@@", html.escape(doc_title))
        .replace("@@CSS@@", css)
        .replace("@@TOC@@", toc_html)
        .replace("@@BODY@@", "\n".join(body_parts))
    )
    return html_doc


# --------------------------------------------------------------- markdown
def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _md_table(el: dict, ctx: RenderContext) -> str:
    el_id = el.get("id", "")
    translated_entry = ctx.translated_tables.get(el_id, {})
    table = translated_entry.get("translated") or el.get("table") or {}
    rows = table.get("rows", [])
    if not rows:
        return ""
    matrix = [[c.get("text", "") for c in r.get("cells", [])] for r in rows]
    if not matrix:
        return ""
    n_cols = max(len(r) for r in matrix)
    matrix = [r + [""] * (n_cols - len(r)) for r in matrix]
    lines = ["| " + " | ".join(_md_cell(c) for c in matrix[0]) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(n_cols)) + " |")
    for r in matrix[1:]:
        lines.append("| " + " | ".join(_md_cell(c) for c in r) + " |")
    return "\n".join(lines)


def render_markdown_document(
    document_dir: Path, *, title: str = "PDFerry", rtl: bool = True, digit_policy: str = "latin"
) -> str:
    document_dir = Path(document_dir)
    elements = _elements(document_dir)
    elements_by_id = {e.get("id", ""): e for e in elements if e.get("id")}
    translated_chunks: list[dict] = _load_translated_chunks(document_dir)
    placeholders_raw = _load_json(document_dir / "placeholders.json", {})
    placeholder_list = placeholders_raw.get("placeholders", []) if isinstance(placeholders_raw, dict) else []
    placeholder_map = {p.get("token"): p.get("element_id") for p in placeholder_list if p.get("token")}
    translated_tables_list: list[dict] = _load_json(document_dir / "translated_tables.json", [])
    translated_tables = _sanitize_translated_tables(
        {t.get("element_id"): t for t in translated_tables_list if t.get("element_id")}
    )
    ctx = RenderContext(
        document_dir=document_dir,
        elements_by_id=elements_by_id,
        placeholder_map=placeholder_map,
        translated_tables=translated_tables,
        translated_by_element={},
        caption_el_by_for={},
        rtl=rtl,
        digit_policy=digit_policy,
    )

    out: list[str] = [f"# {ctx.convert_digits(title)}", ""]
    dir_line = '<div dir="rtl" lang="fa">' if rtl else '<div dir="ltr">'
    out.append(dir_line)
    out.append("")
    toc: list[str] = []
    heading_seq = [0]

    def render_md_placeholder(token: str) -> str:
        m = _PLACEHOLDER_RE.fullmatch(token.strip())
        if not m:
            return token
        kind = m.group(1)
        element_id = placeholder_map.get(token)
        el = elements_by_id.get(element_id or "", {"id": element_id})
        if kind == "TABLE":
            return _md_table(el, ctx)
        if kind == "FIGURE":
            cap = el.get("caption") or el.get("text") or ""
            img = el.get("image_path") or ""
            return f"![{cap}]({img})" if img else f"*[image not extracted]* {cap}"
        if kind == "FORMULA":
            return f"\n$$\n{el.get('text') or ''}\n$$\n"
        if kind == "CODE":
            return f"\n```\n{el.get('text') or ''}\n```\n"
        return token

    def render_md_with_placeholders(text: str) -> str:
        parts: list[str] = []
        pos = 0
        for m in _PLACEHOLDER_RE.finditer(text):
            before = text[pos : m.start()]
            if before:
                parts.append(ctx.convert_digits(before))
            parts.append(render_md_placeholder(m.group(0)))
            pos = m.end()
        after = text[pos:]
        if after:
            parts.append(ctx.convert_digits(after))
        if not parts:
            return ctx.convert_digits(text)
        return "".join(parts)

    for chunk in translated_chunks:
        kind = chunk.get("kind", "prose")
        text = (chunk.get("translated_text") or "").strip() or (chunk.get("source_text") or "")
        first_el = _chunk_element(chunk, ctx)
        el_type = (first_el or {}).get("type", "")
        if kind == "heading":
            heading_seq[0] += 1
            level = 1
            if first_el and first_el.get("type") == "heading":
                level = min(4, max(1, int(first_el.get("level") or 1)))
            h = render_md_with_placeholders(text.strip())
            out.append(f"{'#' * level} {h}")
            out.append("")
            anchor = h.lower().replace(" ", "-")[:60]
            toc.append(f"- [{h}](#{anchor})")
            _ = heading_seq
        elif kind == "list":
            out.append(render_md_with_placeholders(text))
            out.append("")
        elif el_type == "footnote":
            out.append(f"> {render_md_with_placeholders(text)}")
            out.append("")
        elif el_type == "caption":
            out.append(f"*{render_md_with_placeholders(text)}*")
            out.append("")
        else:
            out.append(render_md_with_placeholders(text))
            out.append("")

    out.append("</div>")
    body = "\n".join(out)
    toc_md = (
        ("# فهرست مطالب\n\n" if rtl else "# Contents\n\n") + "\n".join(toc) + "\n\n---\n\n" if toc else ""
    )
    # insert TOC after dir open
    if toc:
        body = body.replace(dir_line + "\n", dir_line + "\n\n" + toc_md, 1)
    return body


# -------------------------------------------------------------------- DOCX
def _docx_escape(text: str) -> str:
    # Strip illegal XML 1.0 control chars (keep tab, newline, carriage return)
    cleaned = "".join(
        ch
        for ch in str(text)
        if ch in ("\t", "\n", "\r")
        or (0x20 <= ord(ch) <= 0xD7FF)
        or (0xE000 <= ord(ch) <= 0xFFFD)
        or (0x10000 <= ord(ch) <= 0x10FFFF)
    )
    return html.escape(cleaned, quote=True)


def _docx_para(text: str, *, style: str | None = None, rtl: bool = True) -> str:
    pstyle = f'<w:pStyle w:val="{style}"/>' if style else ""
    bidi = "<w:bidi/>" if rtl else ""
    ppr_parts = pstyle + bidi
    ppr = f"<w:pPr>{ppr_parts}</w:pPr>" if ppr_parts else ""
    rpr = "<w:rPr><w:rtl/></w:rPr>" if rtl else ""
    return (
        "<w:p>"
        + ppr
        + "<w:r>"
        + rpr
        + f'<w:t xml:space="preserve">{_docx_escape(text)}</w:t></w:r></w:p>'
    )


def _docx_table(rows: list[list[str]], *, rtl: bool = True) -> str:
    if not rows:
        return ""
    n_cols = max(len(r) for r in rows)
    grid = "".join('<w:gridCol w:w="2000"/>' for _ in range(n_cols))
    trs: list[str] = []
    for row in rows:
        cells = row + [""] * (n_cols - len(row))
        tcs = "".join("<w:tc>" + _docx_para(c, rtl=rtl) + "</w:tc>" for c in cells)
        trs.append("<w:tr>" + tcs + "</w:tr>")
    bidi = "<w:tblPr><w:bidiVisual/></w:tblPr>" if rtl else "<w:tblPr/>"
    return "<w:tbl>" + bidi + f"<w:tblGrid>{grid}</w:tblGrid>" + "".join(trs) + "</w:tbl>"


def render_docx_document(
    document_dir: Path,
    output_path: Path,
    *,
    title: str = "PDFerry",
    rtl: bool = True,
    digit_policy: str = "latin",
) -> Path:
    document_dir = Path(document_dir)
    elements = _elements(document_dir)
    elements_by_id = {e.get("id", ""): e for e in elements if e.get("id")}
    translated_chunks: list[dict] = _load_translated_chunks(document_dir)
    placeholders_raw = _load_json(document_dir / "placeholders.json", {})
    placeholder_list = placeholders_raw.get("placeholders", []) if isinstance(placeholders_raw, dict) else []
    placeholder_map = {p.get("token"): p.get("element_id") for p in placeholder_list if p.get("token")}
    translated_tables_list: list[dict] = _load_json(document_dir / "translated_tables.json", [])
    translated_tables = _sanitize_translated_tables(
        {t.get("element_id"): t for t in translated_tables_list if t.get("element_id")}
    )

    ctx = RenderContext(
        document_dir=document_dir,
        elements_by_id=elements_by_id,
        placeholder_map=placeholder_map,
        translated_tables=translated_tables,
        translated_by_element={},
        caption_el_by_for={},
        rtl=rtl,
        digit_policy=digit_policy,
    )

    body: list[str] = [_docx_para(ctx.convert_digits(title), style="Title", rtl=rtl)]

    def render_docx_placeholder(token: str) -> list[str]:
        m = _PLACEHOLDER_RE.fullmatch(token.strip())
        if not m:
            return [_docx_para(token, rtl=rtl)]
        kind = m.group(1)
        element_id = placeholder_map.get(token)
        el = elements_by_id.get(element_id or "", {"id": element_id})
        if kind == "TABLE":
            el_id = el.get("id", "")
            tbl = (translated_tables.get(el_id, {}).get("translated")) or el.get("table") or {}
            rows = [[c.get("text", "") for c in r.get("cells", [])] for r in tbl.get("rows", [])]
            return [_docx_table(rows, rtl=rtl)] if rows else []
        if kind == "FIGURE":
            cap = el.get("caption") or el.get("text") or ""
            note = "[image not extracted]"
            if el.get("image_path"):
                note = f"[image: {Path(el['image_path']).name}]"
            out = [_docx_para(note, rtl=rtl)]
            if cap:
                out.append(_docx_para(cap, style="Caption", rtl=rtl))
            return out
        if kind == "FORMULA":
            return [_docx_para(el.get("text") or "", rtl=rtl)]
        if kind == "CODE":
            return [_docx_para(el.get("text") or "", rtl=rtl)]
        return [_docx_para(token, rtl=rtl)]

    def render_docx_with_placeholders(text: str, style: str | None = None) -> list[str]:
        out: list[str] = []
        pos = 0
        for m in _PLACEHOLDER_RE.finditer(text):
            before = text[pos : m.start()].strip()
            if before:
                out.append(_docx_para(ctx.convert_digits(before), style=style, rtl=rtl))
            out.extend(render_docx_placeholder(m.group(0)))
            pos = m.end()
        after = text[pos:].strip()
        if after:
            out.append(_docx_para(ctx.convert_digits(after), style=style, rtl=rtl))
        if not out and text.strip():
            out.append(_docx_para(ctx.convert_digits(text.strip()), style=style, rtl=rtl))
        return out

    for chunk in translated_chunks:
        kind = chunk.get("kind", "prose")
        text = (chunk.get("translated_text") or "").strip() or (chunk.get("source_text") or "")
        first_el = _chunk_element(chunk, ctx)
        el_type = (first_el or {}).get("type", "")
        if kind == "heading":
            level = 1
            if first_el and first_el.get("type") == "heading":
                level = min(4, max(1, int(first_el.get("level") or 1)))
            body.extend(render_docx_with_placeholders(text.strip(), style=f"Heading{level}"))
        elif kind == "list":
            for ln in text.strip().splitlines():
                if not ln.strip():
                    continue
                m = _LIST_LINE_RE.match(ln)
                item = m.group("rest") if m else ln.strip()
                body.extend(render_docx_with_placeholders("• " + item))
        elif el_type == "footnote":
            body.extend(render_docx_with_placeholders("[footnote] " + text))
        else:
            body.extend(render_docx_with_placeholders(text))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(body)
        + ("<w:sectPr><w:bidi/></w:sectPr>" if rtl else "<w:sectPr/>")
        + "</w:body></w:document>"
    )
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml"
  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1"
  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
  Target="word/document.xml"/>
</Relationships>"""

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document_xml)
    return output_path


# --------------------------------------------------------------- reconstruct
def _is_rtl(rtl_setting: str, target_code: str, target_language: str, override: bool | None) -> bool:
    if override is not None:
        return override
    mode = (rtl_setting or "auto").lower()
    if mode == "always":
        return True
    if mode == "never":
        return False
    lang = (target_code or target_language or "").lower().replace("_", "-")
    name = (target_language or "").lower()
    return lang in RTL_LANGUAGES or name in RTL_LANGUAGES or lang.split("-")[0] in RTL_LANGUAGES


def reconstruct_document(
    document_dir: Path,
    *,
    document: Document | None = None,
    title: str | None = None,
    output_path: Path,
    format: str = "pdf",
    settings: Any | None = None,
    rtl: bool | None = None,
    digit_policy: str | None = None,
    toc: bool | None = None,
    page_numbers: bool | None = None,
    font_family: str | None = None,
    font_path: str | None = None,
    page_size: str | None = None,
    output_dir: Path | None = None,
) -> dict:
    document_dir = Path(document_dir)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    out_cfg = settings.output if settings else None
    langs = settings.languages if settings else None
    rtl_mode = getattr(out_cfg, "rtl", "auto") if out_cfg else "auto"
    target_code = getattr(langs, "target_code", "fa") if langs else "fa"
    target_language = getattr(langs, "target", "Persian") if langs else "Persian"
    source_language = getattr(langs, "source", "English") if langs else "English"
    _ = source_language
    rtl_resolved = _is_rtl(rtl_mode, target_code, target_language, rtl)
    digit_policy_resolved = digit_policy or (
        getattr(out_cfg, "digit_policy", "latin") if out_cfg else "latin"
    )
    toc_resolved = toc if toc is not None else (getattr(out_cfg, "toc", True) if out_cfg else True)
    page_numbers_resolved = (
        page_numbers
        if page_numbers is not None
        else (getattr(out_cfg, "page_numbers", True) if out_cfg else True)
    )
    font_family_resolved = font_family or (
        getattr(out_cfg, "font_family", "Vazirmatn") if out_cfg else "Vazirmatn"
    )
    font_path_resolved = font_path or (getattr(out_cfg, "font_path", None) if out_cfg else None)
    page_size_resolved = page_size or (getattr(out_cfg, "page_size", "A4") if out_cfg else "A4")
    fmt = (format or "pdf").lower()
    if fmt == "md":
        fmt = "markdown"

    doc_title = title
    if not doc_title and document and document.metadata.title:
        doc_title = document.metadata.title
    doc_title = doc_title or (Path(document.source_path).stem if document else document_dir.name)

    report = BuildReport(
        document_id=document.document_id if document else document_dir.name,
        output_path=str(output_path),
        format=fmt,
        rtl=rtl_resolved,
        digit_policy=digit_policy_resolved,
        page_numbers=page_numbers_resolved,
        toc=toc_resolved,
    )
    # validation summary (Phase 4), read-only
    validation_report = _load_json(document_dir / "validation_report.json", {})
    report.validation_report_present = bool(validation_report)
    if validation_report:
        report.validation_chunks_needs_review = int(validation_report.get("chunks_needs_review", 0))

    # structural integrity of the IR (chunk <-> element references, coverage,
    # order); reported only in build_report.json, never rendered into the document
    from ..validation.structure import format_structure_issues, verify_document_structure

    structure_chunks = _load_translated_chunks(document_dir)
    structure_elements = _elements(document_dir)
    structure_result = verify_document_structure(structure_chunks, structure_elements)
    report.structure_issues = format_structure_issues(structure_result)
    report.structure_errors = sum(1 for i in structure_result if i.severity == "error")

    rendered_html = render_html_document(
        document_dir,
        document=document,
        title=doc_title,
        rtl=rtl_resolved,
        digit_policy=digit_policy_resolved,
        font_family=font_family_resolved,
        font_path=font_path_resolved,
        page_size=page_size_resolved,
        toc=toc_resolved,
        page_numbers=page_numbers_resolved,
        target_language=target_language,
        target_code=target_code,
        report=report,
    )

    html_path = output_path.with_suffix(".html") if output_path.suffix.lower() != ".html" else output_path
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(rendered_html, encoding="utf-8")
    report.html_path = str(html_path)

    if fmt == "html":
        report.output_path = str(html_path)
        # `output_path` html itself
        if output_path.suffix.lower() == ".html" and output_path != html_path:
            shutil.copyfile(html_path, output_path)
            report.output_path = str(output_path)
    elif fmt == "markdown":
        md = render_markdown_document(
            document_dir,
            title=doc_title,
            rtl=rtl_resolved,
            digit_policy=digit_policy_resolved,
        )
        output_path.write_text(md, encoding="utf-8")
        report.output_path = str(output_path)
    elif fmt == "docx":
        render_docx_document(
            document_dir,
            output_path,
            title=doc_title,
            rtl=rtl_resolved,
            digit_policy=digit_policy_resolved,
        )
        report.output_path = str(output_path)
    elif fmt == "pdf":
        try:
            from weasyprint import HTML
        except Exception as exc:
            raise RuntimeError(f"WeasyPrint not available: {exc}") from exc
        HTML(filename=str(html_path), url_fetcher=_safe_url_fetcher).write_pdf(str(output_path))
        report.output_path = str(output_path)
        try:
            import pymupdf

            with pymupdf.open(str(output_path)) as pdf_doc:
                report.page_count = len(pdf_doc)
        except Exception:
            try:
                import pymupdf as fitz

                with fitz.open(str(output_path)) as pdf_doc:
                    report.page_count = len(pdf_doc)
            except Exception:
                report.page_count = 0
    else:
        raise ValueError(f"unknown format {fmt!r}; pdf|html|markdown|docx")

    report_dict = asdict(report)
    report_path = (output_dir or document_dir) / "build_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    report_dict["build_report_path"] = str(report_path)
    return report_dict


# ------------------------------------------------------------ Reconstructor
class HTMLWeasyPrintReconstructor:
    """Roadmap `Reconstructor`: translated structure -> RTL/LTR HTML + WeasyPrint PDF."""

    name = "html-weasyprint"

    def reconstruct(
        self,
        document: Document,
        *,
        translations: dict[str, str],
        output_path: Path,
        config: object | None = None,
    ) -> Any:
        """Roadmap-compatible reconstruction from in-memory translations.

        `translations`: chunk_id or element_id -> translated text. We write a
        *sidecar* render dir; original extraction is NOT mutated. `config` may
        carry `document_dir`, `rtl`, `digit_policy`, `toc`, `page_numbers`,
        `format`, `title`, `settings`. When `document_dir` with
        `translated_chunks.json` exists, we render from disk (full fidelity).
        """
        from ..reconstruction.base import ReconstructionResult

        cfg = config if isinstance(config, dict) else {}
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fmt = str(cfg.get("format", "pdf"))
        rtl = cfg.get("rtl")
        digit_policy = cfg.get("digit_policy")
        document_dir = Path(cfg.get("document_dir")) if cfg.get("document_dir") else None

        if document_dir and (document_dir / "translated_chunks.json").exists():
            result = reconstruct_document(
                document_dir,
                document=document,
                output_path=output_path,
                format=fmt,
                settings=cfg.get("settings"),
                rtl=rtl if isinstance(rtl, bool) else None,
                digit_policy=digit_policy if isinstance(digit_policy, str) else None,
                title=cfg.get("title"),
                output_dir=output_path.parent,
            )
            return ReconstructionResult(
                output_path=str(output_path),
                format=fmt,
                page_count=int(result.get("page_count", 0)),
                rtl=bool(result.get("rtl", True)),
            )

        # in-memory fallback: build a scratch render dir; never mutate `document`
        scratch = output_path.parent / f".render_{output_path.stem}"
        scratch.mkdir(parents=True, exist_ok=True)
        pages = [
            {"page_number": p.page_number, "elements": [e.model_dump(mode="json") for e in p.elements]}
            for p in document.pages
        ]
        (scratch / "elements.json").write_text(
            json.dumps({"pages": pages}, ensure_ascii=False), encoding="utf-8"
        )
        chunks: list[dict] = []
        for i, el in enumerate(document.all_elements):
            if not el.translatable:
                continue
            chunk_id = f"chunk_{i}"
            kind = (
                "heading"
                if el.type.value == "heading"
                else "list"
                if el.type.value == "list_item"
                else "prose"
            )
            source = el.text or ""
            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "document_id": document.document_id,
                    "source_text": source,
                    "element_ids": [el.id],
                    "page_start": el.page_number,
                    "page_end": el.page_number,
                    "page_range": str(el.page_number),
                    "kind": kind,
                    "translated_text": translations.get(chunk_id) or translations.get(el.id) or source,
                    "status": "validated",
                }
            )
        (scratch / "translated_chunks.json").write_text(
            json.dumps(chunks, ensure_ascii=False), encoding="utf-8"
        )
        result = reconstruct_document(
            scratch,
            document=document,
            output_path=output_path,
            format=fmt,
            settings=cfg.get("settings"),
            rtl=rtl if isinstance(rtl, bool) else None,
            digit_policy=digit_policy if isinstance(digit_policy, str) else None,
            title=cfg.get("title"),
            output_dir=output_path.parent,
        )
        return ReconstructionResult(
            output_path=str(output_path),
            format=fmt,
            page_count=int(result.get("page_count", 0)),
            rtl=bool(result.get("rtl", True)),
        )


def restore_placeholders_markdown(text: str, mapping: dict[str, str]) -> str:  # convenience
    return _PLACEHOLDER_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)
