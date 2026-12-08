"""EARLY RTL SPIKE (roadmap §13; TODO end-of-Phase-3).

Produce a ROUGH readable Persian PDF from translated chunks. This is a spike to
surface RTL problems early; the POLISHED reconstruction (tables/figures/TOC/
page numbers/font embedding/fallbacks/`Reconstructor`, DOCX/Markdown fallbacks)
is Phase 5. NOT a claim of final quality.

RTL via HTML `dir="rtl"` + CSS; WeasyPrint (harfbuzz shaping). Persian font from
config; system fallback if Vazirmatn not provided. Digit policy configurable.
"""

from __future__ import annotations

import html
from pathlib import Path

from ..chunking import restore_placeholders

PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_FALLBACK_FONTS = '"Vazirmatn","DejaVu Sans","FreeSans","Noto Sans Arabic",sans-serif'


def apply_digit_policy(text: str, policy: str = "latin") -> str:
    """latin | persian. We don't silently convert facts; policy is explicit config."""
    if policy == "persian":
        return text.translate(PERSIAN_DIGITS)
    return text


def _css(font_family: str, font_path: str | None, rtl: bool) -> str:
    font_face = ""
    if font_path:
        font_path_resolved = Path(font_path).resolve()
        if font_path_resolved.exists():
            safe_family = str(font_family).replace('"', "").replace("'", "").replace(";", "").replace("}", "")
            font_face = (
                f'@font-face {{ font-family: "{safe_family}"; src: url("{font_path_resolved.as_uri()}"); }}'
            )
    direction = "rtl" if rtl else "ltr"
    safe_family = str(font_family).replace('"', "").replace("'", "").replace(";", "").replace("}", "")
    return f"""
    {font_face}
    @page {{ size: A4; margin: 20mm; }}
    body {{
      direction: {direction};
      font-family: "{safe_family}", {_FALLBACK_FONTS};
      line-height: 1.7;
      font-size: 11pt;
    }}
    h1, h2 {{ line-height: 1.3; }}
    p {{ text-align: justify; }}
    table {{ border-collapse: collapse; width: 100%; direction: {direction}; }}
    td, th {{ border: 1px solid #444; padding: 4px 6px; }}
    """


def chunks_to_html(
    translated_chunks: list[dict],
    *,
    rtl: bool = True,
    digit_policy: str = "latin",
    font_family: str = "Vazirmatn",
    font_path: str | None = None,
    title: str = "PDFerry",
    placeholder_originals: dict[str, str] | None = None,
) -> str:
    lang = "fa" if rtl else "en"
    direction = "rtl" if rtl else "ltr"
    placeholder_originals = placeholder_originals or {}
    body_parts: list[str] = []
    for c in translated_chunks:
        text = c.get("translated_text") or c.get("source_text") or ""
        text = restore_placeholders(text, placeholder_originals)
        text = apply_digit_policy(text, digit_policy)
        kind = c.get("kind", "prose")
        esc = html.escape(text).replace("\n", "<br/>")
        if kind == "heading":
            body_parts.append(f"<h1>{esc}</h1>")
        else:
            body_parts.append(f"<p>{esc}</p>")
    body = "\n".join(body_parts)
    return f"""<!DOCTYPE html><html dir="{direction}" lang="{lang}"><head><meta charset="utf-8">
<title>{html.escape(title)}</title><style>{_css(font_family, font_path, rtl)}</style></head>
<body>{body}</body></html>"""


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


def render_rough_persian_pdf(
    translated_chunks: list[dict],
    output_path: Path,
    *,
    rtl: bool = True,
    digit_policy: str = "latin",
    font_family: str = "Vazirmatn",
    font_path: str | None = None,
    title: str = "PDFerry",
    placeholder_originals: dict[str, str] | None = None,
) -> Path:
    try:
        from weasyprint import HTML
    except Exception as exc:
        raise RuntimeError(f"WeasyPrint not available: {exc}") from exc
    html_doc = chunks_to_html(
        translated_chunks,
        rtl=rtl,
        digit_policy=digit_policy,
        font_family=font_family,
        font_path=font_path,
        title=title,
        placeholder_originals=placeholder_originals,
    )
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    HTML(string=html_doc, url_fetcher=_safe_url_fetcher).write_pdf(str(output_path))
    return output_path


def build_placeholder_originals(placeholders: list[dict], elements: list[dict]) -> dict[str, str]:
    """token -> original non-prose text (for spike restoration)."""
    by_id = {e["id"]: e for e in elements}
    out: dict[str, str] = {}
    for p in placeholders:
        el = by_id.get(p["element_id"])
        token = p["token"]
        if not el:
            out[token] = token
            continue
        kind = p["kind"]
        if kind == "TABLE" and el.get("table"):
            rows = el["table"].get("rows", [])
            out[token] = " | ".join(" / ".join(c["text"] for c in r["cells"]) for r in rows)
        elif kind == "FIGURE":
            out[token] = el.get("caption") or "[figure]"
        else:
            out[token] = el.get("text", token)
    return out
