# Phase-5 RTL Checklist (Persian + LTR) — sample PDF

**Sample:** `samples/benchmarks/synthetic-digital-10p.pdf` (10-page **synthetic**; not a real
benchmark). **Output:** `data/doc_synthetic-digital-10p_.../translated.pdf`; HTML sidecar
`translated.html`; `build_report.json`. **Renderer:** `HTMLWeasyPrintReconstructor` /
`reconstruct_document`; HTML+CSS templates `reconstruction/templates/document.html` + `print.css`;
embedded **Vazirmatn** (Regular + SemiBold, SIL OFL; `fonts/`); system fallbacks `FreeSans`,
`DejaVu Sans`, `Noto Sans Arabic`, sans-serif. **Model:** rendering checks are independent of LLM;
translations in `translated_chunks.json` are real Phase-3 output (poor model quality recorded, not a
rendering failure).

**Automatic checks in `tests/test_reconstruction.py` + `build_report.json`.** We cannot view images in
this environment; verification used PDF structure extraction + HTML inspection + **bbox column-order
test** + content-presence checks. **Human visual review is REQUIRED** (exit criterion; nothing
claimed as passed by a human).

## Rendering features

- [x] HTML template + CSS; **RTL (Persian) `dir="rtl"`, `direction: rtl`, `lang="fa"`**; **LTR
      `dir="ltr"`, `direction: ltr`, `lang="en"`**; logical `margin-inline`, `padding-inline`,
      `text-align: start`, `caption-side`, `li::marker`.
- [x] **Embedded Persian font** Vazirmatn; Persian-specific letters (`پ چ ژ گ ک ی`); verified in PDF
      `get_fonts()` (`Vazirmatn`, `Vazirmatn-Bold`); **fallback** test (`NoSuchFont` + missing
      `font_path` renders via system fonts; `@font-face` omitted; CSS fallback chain retained);
      Latin terms rendered via fallback Latin fonts. `output.font_family`, `output.font_path`.
- [x] **Headings** `h1`..`h4` + `.doc-title`; `h1.level`; heading ids `h1..`; `break-after`;
      per-chunk `chapter`/`section` available. **Paragraphs**; `p`; justified `text-align`; `orphans`
      / `widows`; `unicode-bidi` note: WeasyPrint version doesn't support `unicode-bidi: isolate`;
      relies on `dir` + browser/WeasyPrint bidi.
- [x] **Lists**: `ul` + `ol`; `li`; nested; numbered + bullet; markdown list parsing; `- `/`* `/`+ `/
      `• `/`1. `/`1) `/`a. `; translation list-count validation (P4).
- [x] **Footnotes**: `<aside class="footnote" role="doc-footnote">`; `.footnote`; `sup`; rendered
      from extracted `footnote` elements; source `footnote_ref` preserved in elements; markdown `> ` +
      docx `[footnote]`. (Footnote numbering to body markers is rendering-simple, not perfectly
      re-linked; honest.)
- [x] **Images + captions**: `<figure dir=...>`, `<img src=file://...>`, `<figcaption>`; extracted
      `image_path`; `caption`; `caption_for`; translated caption preferred; `[image not extracted]`
      when no image; `figures_rendered`, `figures_missing_image`, `captions_rendered`.
- [x] **Tables**: `<table dir="rtl">` + `direction: rtl`; `<thead>` + `<tbody>`; `<th>`; `<caption>`;
      `colspan`, `rowspan`; `n_cols`; translated cells cell-by-cell (P3); `translated_tables.json`;
      **RTL column order verified**: first column rendered rightmost; subsequent columns proceed
      leftwards (bbox test `A.x0 > B.x0 > C.x0`); numeric/mixed cells handled; tables never sent as
      free prose.
- [x] **Table of contents**: `<nav class="toc">`; headings harvested; `<a href="#hN">`; nested
      `.level-1..4`; Persian `فهرست مطالب` / LTR `Contents`; `target-counter(attr(href), page, ...)`;
      `leader(".")`; `page-break-after`; `toc` config + `--toc/--no-toc`.
- [x] **Page numbers**: CSS `@page @bottom-center content: counter(page, decimal|persian)`;
      `page_numbers` + `--page-numbers/--no-page-numbers`; `@top-center` running title.
- [x] **Digit policy**: `output.digit_policy` `latin|persian`, `--digits`; `apply_digit_policy`;
      Latin digits preserved by default; Persian conversion explicit; **URLs/emails not digit-converted**;
      placeholder + URL numeric preservation checks (P4); page counter `persian`.
- [x] **Mixed-direction text**: Persian + English terms + `PyMuPDF`, numbers, punctuation `.` `،` `؛`
      `:` `!` `؟` `?` `(` `)` `[` `]` `«` `»` `“` `”`, URLs `http(s)`, emails; LTR islands
      `<a dir="ltr">`, `<span dir="ltr">`; `.ltr`, `[dir="ltr"]`, `.url`, `.email`; `overflow-wrap`.
      Content not silently dropped in HTML + PDF checks.
- [x] **PDF output**: WeasyPrint `HTML(...).write_pdf`; `A4`; `page_size`; `@page` margins;
      `page_count`; **rendered Persian PDF**; `@font-face` embedded; `format=pdf`.
- [x] **Fallback outputs**: **Markdown** (`render_markdown_document`; RTL `<div dir="rtl" lang="fa">`;
      headings; lists; tables; footnotes; image refs; `[[...]]` restored; `format=markdown`); **DOCX**
      (`render_docx_document`; minimal OOXML; `w:bidi`, `w:rtl`, `w:bidiVisual`, `w:pStyle`;
      headings; lists; tables; RTL `w:sectPr`; `format=docx`). **HTML** `format=html`. No pandoc /
      python-docx needed; no new runtime dependency. **Pandoc fallback documented but not required.**
      Layout-preserving mode remains Phase 8.
- [x] **CLI `build`, `run-all`.** `build --format pdf|html|markdown|docx`; `--output`, `--title`,
      `--rtl/--ltr`, `--digits`, `--toc/--no-toc`, `--page-numbers/--no-page-numbers`, `--font`,
      `--font-path`, `--page-size`, `--json`. `run-all` prescan→translate→(validation in translate)
      →build.
- [x] **Reconstructor** `HTMLWeasyPrintReconstructor`; `ReconstructionResult`; in-memory +
      document_dir modes. **Nothing mutated.**

## Mixed-direction checklist (tests)

1. Persian paragraph + `English` term + `PyMuPDF`.
2. Number `3.50`; digit policy.
3. URL `https://example.com/a1?x=1`.
4. Email.
5. Parentheses `(` `)`, Persian `«»`, `“”`.
6. Punctuation `.` `،` `؛` `؟` `!`.
7. Heading + list + table in RTL.
8. English term inside Persian sentence.
9. LTR document + RTL document.

## Known rendering limitations (honest)

- **WeasyPrint 70** doesn't support `unicode-bidi: isolate`, `unicode-bidi: embed`, CSS `dir`, CSS
  `lang`, `word-break: break-word`, `overflow-wrap` value variants recorded; rely on `dir` attr +
  WeasyPrint bidi + `overflow-wrap`. Bidi edge cases (nested parentheses around mixed runs,
  punctuation at direction boundaries, numbers next to English) need human visual check.
- **Vazirmatn variant vendored** is `Vazirmatn UI NL` (Persian-focused; reduced Latin); registered
  as `Vazirmatn`; Latin uses system fallback. Full Vazirmatn (with Latin + hinted variants) can be
  dropped in `fonts/` + `output.font_path`.
- **Footnote** rendering in-place; footnote *reference marker* re-linking not perfect.
- **TOC** requires headings; empty TOC renders honestly.
- **Translation quality** on the synthetic sample is limited by local `qwen2.5:3b`; rendering checks
  don't measure translation accuracy. **P4** `needs_review`/`retry`/`review approve` clear flagged
  chunks first.
- **Images** are rendered if extracted `image_path` exists; `[image not extracted]`.

## Human visual checklist (for user review)

- [ ] Persian reads RTL; paragraph alignment + justification.
- [ ] Headings/lists/footnotes order.
- [ ] Mixed English inside Persian; punctuation + parentheses direction.
- [ ] URLs not broken; LTR islands.
- [ ] Image + caption; table RTL column order + cell direction + alignment.
- [ ] TOC pages + leaders; page numbers correct; Persian digit policy choice.
- [ ] Font rendering/shaping + fallback; bold.
- [ ] LTR sample.
- [ ] `needs_review` chunks corrected before final.

**Checklist status:** automatic checks passed; **human visual review pending user.**
