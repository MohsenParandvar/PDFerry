# Phase 7 Report: Layout-Preserving Translation (optional)

**User changed Phase-7 scope: Layout-Preserving Translation, not production infrastructure.**
**Production infra from original roadmap §11 / older checklist is NOT built.**
**Total tests at completion: 177 passed; ruff clean.** **Docker images NOT downloaded** (user); Docker
Compose scaffolding only; `docker compose config` (no pull/up/build).

## Done

**`reconstruction/layout_preserving.py`.**

- **Inputs** immutable `elements.json`; `translated_chunks.json`; `placeholders.json`;
  `translated_tables.json`; original PDF; `document`. **Nothing mutated.** Separate `layout.json`,
  `layout_report.json`.
- **CLI** `pdferry build <pdf> --format layout-pdf`; aliases `layout`, `preserve-layout`,
  `layout-preserving`, `layout_pdf`. `--min-font-scale`. `--output`. `--rtl/--ltr`. `--digits`.
  `--font`, `--font-path`, `--title`, `--page-size`, `--toc`, `--page-numbers`.
- **`pdferry run-all <pdf> --format layout-pdf`.** `run-all` output `translated-layout.pdf`.
- **Reconstructor** `reconstruct_layout_document`. Phase-5 `reconstruct_document` unaffected.
- **Original page size preserved**; original PDF copied per page; **image-only + untranslated pages
  copied**; original images + line art preserved; **image bbox untouched**; test verifies no image
  relocation when rendered.
- **Source block replacement** renderable `heading`, `paragraph`, `list_item`, `caption`, `footnote`,
  `reference`. `non-renderable` `table`, `figure`, `formula`, `code`, `header`, `footer`, etc. not
  removed. Non-prose placeholders stripped from prose when original content remains.
- **BBoxes** PyMuPDF rect `x0,y0,x1,y1`; `BBox` **dict** + list; `_rect`; clamp; padded only by PyMuPDF
  internally; original `elements.json` unchanged. `page.add_redact_annot(rect, fill=None)`.
- **Redaction** `page.apply_redactions(images=PDF_REDACT_IMAGE_NONE, graphics=PDF_REDACT_LINE_ART_NONE,
  text=PDF_REDACT_TEXT_REMOVE)`. Preserve images + vector art. **Only text in replaced renderable bboxes
  removed.**
- **Insertion** `page.insert_htmlbox(rect, fragment, css=..., scale_low=min_font_scale, archive=...)`.
  **RTL `dir="rtl"`, `direction: rtl`, `text-align:right`, `lang=fa`; LTR**; Persian + English mixed
  direction; URLs + punctuation + numbers rely on shaping/bidi; **Vazirmatn** `@font-face` + fallbacks
  `FreeSans`, `DejaVu Sans`, `Noto Sans Arabic`.
- **Font info, size, line spacing per block.** `BlockLayout`. Original `font_name`, `font_size`. Match
  PyMuPDF source block by bbox overlap. `line_spacing` = clamped `1.0..3.0` CSS `line-height`, observed
  `line_spacing_pt`, `n_lines`, `n_spans`, `n_blocks_matched`. `original_text`. Fallback `1.4`.
  - render `font-size` original `font_size`; `line-height`; original font name recorded; output target
    Persian uses Vazirmatn.
  - `layout.json`.
- **Auto font shrink + overflow.** `insert_htmlbox` automatic scaling; `scale_low`; `min_font_scale`
  default `0.55`; `auto_scaled_down`; check `spare_height=-1`, `scale < min_font_scale`, insertion
  exception; `overflow_failed`; test strict-no-shrink + tiny rect + huge output.
- **Per-page fallback.** Can render **only when every renderable element on page has a single-element
  translation** + no `ambiguous_chunks`. Failure triggers `_render_standard_page`.
  - **Fallback reasons** multi-element chunk; missing single-element translation; no renderable items;
    rect too small; overflow; insert/redact error; standard render error.
  - **`_render_standard_page`.** Phase-5 renderer on page-filtered elements + chunks; title; RTL;
    digits; placeholders + translated tables. **Remove** per-page `doc-title`.
  - **Last resort original copy** + recorded if standard rendering fails; **never silently drop page**.
  - `fallback_pages`, `pages_standard_fallback`, `pages_failed_layout`, `pages_copied_untranslated`,
    `pages_layout_rendered`, `per_page`.
- **Report.** `pages_total`, `pages_rendered`, `elements_*`, `blocks_with_font_info`,
  `blocks_with_line_spacing`, `images_preserved`, `images_total`, `auto_scaled_down`, `format`, `rtl`,
  `digit_policy`, `min_font_scale`.
- **Lists/footnotes/captions.** list items rendered in own original line/block; marker; separate
  contiguous list reconstruction not perfect; footnote in original bbox; caption in original bbox;
  original caption separate content preserved + translated caption possible.
- **Digit policy** `latin|persian`; explicit; no silently converting facts; `apply_digit_policy`.
  **Source number + URL + placeholder** checks happen P4; rendering doesn't fabricate.
- **Docker scaffolding** `docker-compose.layout.yml`; `Dockerfile`. `image: pdferry:phase7-local`;
  `pull_policy: never`. Volumes samples/data/fonts. **No service pulls.** No secrets. **`docker
  compose -f docker-compose.layout.yml config` passed.** `build` + `up` **not run.**
  - Checklist said "Docker Compose for all services"; Phase-7 actual layout-preserving needs no
    external services; compose runs `pdferry-layout`. Production infra (Celery/Redis/PostgreSQL/MinIO)
    NOT in changed Phase-7.
- **Baseline comparison** `scripts/compare_baseline.py`. `docs/phase-7-layout-comparison.md`. `docs/
  phase-7-baseline-metrics.json`. **pdf2zh / BabelDOC** not run / no outputs / no Docker; no invented
  results. What can compare if outputs provided.

## Tests

`tests/test_layout_preserving.py`. Fault + rendering checks. Full `pytest` **177 passed**; ruff clean.
Real run on synthetic-digital-10p.

## Honest limitations

- **Multi-element P3 chunks** can't map per element faithfully; per-page fallback. A **per-element
  re-translation** layout pipeline would improve real-world coverage; not silently split chunks.
- **Translation quality** can't be fixed by rendering; P4 `needs_review`, `retry`, `review`, golden
  references + human acceptance.
- **Exact original typesetting** not guaranteed. Original fonts can't render Persian; output Vazirmatn;
  original line spacing + size preserved where possible; `insert_htmlbox` auto-shrink; overflow
  fallback.
- **Multi-column + complex pages** may fallback. **Rotated pages** not perfect. **Tables inside original
  table bboxes** not rebuilt in layout mode; original tables are preserved, P5 standard table rendering
  used in fallback; translated tables require per-element/standard pipeline. **No table cell layout
  mapping in P7** unless per-page fallback.
- **Images + captions** image not moved; caption can move if renderable caption rect translation + layout
  fit; `[image not extracted]`. **Image translation inside pixels** not supported.
- **Formula + code** preserved original, not translated; formula conversion not added.
- **Footnote** rendering in original rect; re-numbering + back-references not perfect.
- **OCR/scanned pages** original scan image + extracted text redaction? `apply_redactions` would remove
  text over image if a renderable element overlaps image; `PDF_REDACT_IMAGE_NONE` keeps image but
  original scanned lettering inside image cannot be removed. Fallback + human review.
- **WeasyPrint + insert_htmlbox** shaping + bidi supports mixed direction but human RTL checklist
  still pending. **PDF text extraction returns shaped Persian**, so raw Unicode substring checks on
  rendered PDF aren't always reliable.
- `font_path` accepted but layout renderer uses bundled Vazirmatn `@font-face`; custom embedding not
  implemented. `font_family`.
- **TOC + page numbers** original page numbering preserved; no insertion of new TOC pages in layout
  mode; P5 standard renders TOC.
- **No pdf2zh/BabelDOC**, no Docker image pulls, no cloud, no human references.
- **`Docker Compose for all services`** can't mean production infra under changed Phase-7; minimal
  layout service scaffold + `pull_policy:never`.

## Results

**Constructed test pages:** `pages_layout_rendered`, `auto_scaled_down`, image bbox + preservation,
RTL/LTR, mixed-direction, font/size/line-spacing, `layout.json`, fallback. **Auto shrink test
`scale < 1`. Overflow test `spare=-1`.**

**Real synthetic-digital-10p:** output `docs` + `/tmp/phase7-layout.pdf`; **10 output pages matching
10 source**; `pages_standard_fallback=10`, `pages_layout_rendered=0`, `pages_copied_untranslated=0`,
`elements_layout_rendered=0`, `elements_fallback=34`, `elements_skipped_untranslated=24`,
`blocks_with_font_info=34`, `blocks_with_line_spacing=34`, `images_total=0`, `images_preserved=0`.
Why fallback: real P3 chunks combine multiple renderable elements; not every renderable has a
single-element translated chunk; P3/P4 output `needs_review`. **Not** a rendering bug on eligible
pages.

**Comparison:** `docs/phase-7-layout-comparison.md`.

## Decisions

**ADR-0025.** Reuses ADR-0009 fonts/digits, ADR-0021 placeholders + rendering, ADR-0023, ADR-0024.

## Needed from me

1. **Per-element translation output** or accept per-page fallback.
2. Complex PDFs + **human review** of layout fit, image/caption position, tables, footnotes, scans,
   mixed direction.
3. Choose `min_font_scale`, `font`, `digit_policy`, `rtl`, output dir.
4. If Phase-7 production infra is wanted instead/also, provide updated checklist; user changed Phase-7
   here.

## Proposed next step

**Per-element layout-preserving translation pipeline** (re-chunk one renderable element per chunk +
translate + render + P4 retry); **real complex + scanned sample**; human RTL + layout checklist; then
original **Phase 8 Layout-Preserving deepening** / Phase-7 production infra only if checklist restored.
