# Phase 5 Report: Reconstruction and RTL

**Phase order respected; Phase 4 verified (141 tests) before starting; Phase 5 adds reconstruction; stops at boundary.**
**Total tests at completion: 160 passed; ruff clean.** **Phase-4 `needs_review` can be cleared first (`retry`, `review export/import/approve`).**

## Done

**Reconstruction core** (`src/pdferry/reconstruction/render.py`; implements roadmap `Reconstructor`
+ `HTMLWeasyPrintReconstructor`; `ReconstructionResult`; P3 `rtl_spike` preserved, not replaced):

- **HTML templates + CSS** `reconstruction/templates/document.html`, `print.css`; **RTL (Persian)
  `dir="rtl"`, `direction: rtl`, `lang="fa"`; LTR `dir="ltr"`, `direction: ltr`, `lang="en"`;
  `output.rtl` `auto|always|never`**; logical CSS (`margin-inline`, `padding-inline`, `text-align:
  start`, `caption-side`); typography; `@page`; print CSS; `page_size`.
- **Embedded Persian font** **Vazirmatn** Regular + SemiBold (SIL **OFL** `fonts/OFL.txt`); vendored
  `fonts/Vazirmatn-Regular.ttf`, `fonts/Vazirmatn-SemiBold.ttf`. `@font-face`; `output.font_family`
  (`Vazirmatn`); `output.font_path`; **fallback chain** `FreeSans`, `DejaVu Sans`, `Noto Sans
  Arabic`, sans-serif; Latin via system Latin fonts; **test fallback** (no such family/path renders;
  `@font-face` omitted); **Persian glyphs verified**.
- **Headings** h1-h4 + `.doc-title`; levels; ids; **paragraphs**; **lists** `ul`/`ol`; nested;
  bullets + numbered + letter + Persian; markdown lists; **footnotes** `aside.footnote`; **images +
  captions** `figure`/`img`/`figcaption`; `image_path`; `caption_for`; translated caption preference;
  `[image not extracted]`.
- **Tables** `table`; `th`/`td`; `thead`/`tbody`; `caption`; `colspan`; `rowspan`; `n_cols`;
  `has_header_row`; `is_header`; **translated cells** from `translated_tables.json`; **RTL column
  order** (`dir="rtl"` + `direction: rtl`; verified first column rightmost, rest leftwards); numeric
  cells preserved; **tables never sent as prose.**
- **TOC** `nav.toc`; headings; anchors; nested levels; Persian `فهرست مطالب` / `Contents`; `leader
  + target-counter(attr(href), page, decimal|persian)`; `output.toc`.
- **Page numbers** `@page @bottom-center`; `counter(page, decimal|persian)`; `@top-center`;
  `output.page_numbers`.
- **Digit policy** `output.digit_policy` `latin|persian`; CLI `--digits`; `apply_digit_policy`; URLs
  + emails + code + formula + placeholders not corrupted; Latin preserved default (**ADR-0009**);
  page-number style.
- **Mixed-direction** Persian + English + numbers + punctuation + URLs + emails; LTR islands
  (`dir="ltr"`, `.ltr`, `.url`, `.email`, `<bdi>` intent); no content dropping; tests incl.
  parentheses, `؟` `!` `،` `؛` `«»` `“”`, `http`.
- **WeasyPrint PDF output**; `page_count`; `format=pdf`.
- **Fallback outputs** **Markdown** (`render_markdown_document`; `format=markdown`; RTL wrapper;
  TOC; headings; lists; tables; images; footnotes; placeholders) + **DOCX** (`render_docx_document`;
  `format=docx`; minimal OOXML; `w:bidi`, `w:rtl`, `w:bidiVisual`, `w:pStyle`; headings; lists;
  tables; captions in image case; RTL `w:sectPr`); **HTML** (`format=html`); no pandoc / python-docx
  / new runtime dependency. Layout-preserving mode remains Phase 8.
- **CLI `build`, `run-all`.** `build <pdf> --format pdf|html|markdown|docx --output --title --rtl/--ltr
  --digits --toc/--no-toc --page-numbers/--no-page-numbers --font --font-path --page-size --json`.
  `run-all <pdf> --provider --no-llm --skip-glossary-approval --format --output --json`. `run-all`
  runs `prescan -> translate (+P4 validation) -> reconstruct`.
- **Build report** `build_report.json`; per-document counts (`chunks_total`, `rendered`, `untranslated`,
  `needs_review`, headings, paragraphs, lists, `list_items`, `footnotes`, `figures`, `captions`,
  `tables`, `placeholders_restored`, `placeholders_unresolved`, `toc`, `page_numbers`, `page_count`,
  `validation_*`, `html_path`, `output_path`, `rtl`, `digit_policy`, `format`); nothing silently
  dropped; untranslated chunks rendered from source + marked.

**RTL checklist** `docs/phase-5-rtl-checklist.md`. **Sample** `docs/phase-5-sample.pdf` rendered from
the 10-page synthetic sample; output HTML sidecar + `build_report`.

## How to run

```bash
uv run pytest && uv run ruff check .

pdferry translate <pdf>
pdferry validate  <pdf>
pdferry retry     <pdf>                # clear needs_review
pdferry review    export <pdf>
pdferry review    import <pdf> corrections.json
pdferry review    approve <pdf> [--chunk-id X ...]

pdferry build <pdf>                                    # RTL Persian PDF; embedded Vazirmatn; TOC + page numbers
pdferry build <pdf> --format markdown --output out.md  # fallback
pdferry build <pdf> --format docx    --output out.docx # fallback
pdferry build <pdf> --format html    --output out.html
pdferry build <pdf> --digits persian                   # Persian digits; default latin
pdferry build <pdf> --ltr                              # LTR
pdferry build <pdf> --no-toc --no-page-numbers
pdferry build <pdf> --font-path fonts/Vazirmatn-Regular.ttf
pdferry run-all <pdf> [--no-llm] [--provider X] [--skip-glossary-approval] [--format pdf]
```

## Results (real outputs, not invented)

- **Full tests:** 160 passed (141 Phase-4 + 19 Phase-5; was 80 at Phase-3); **ruff** clean.
- **Real sample render:** `samples/benchmarks/synthetic-digital-10p.pdf`; PDF `docs/phase-5-sample.pdf`;
  **Vazirmatn + Vazirmatn-Bold embedded**; **3 output pages** rendered (page count not page-preserving;
  Phase-8 layout mode not built); `chunks_total=20`, `chunks_rendered=20`, `chunks_untranslated=0`,
  `headings`, `paragraphs`, `lists`, `toc_entries`, `page_count` recorded in `build_report`; no
  placeholders in this sample; no OCR/translation error conflation.
- **Rendering checks:** `dir`, `lang`, `direction`, font `@font-face`, fallbacks, heading/para/list/
  footnote markup, figure + caption, `<table dir=rtl>`, translated cells, `<th>`, `thead`, `tbody`,
  **RTL column order in PDF bboxes**, TOC + `target-counter`, page numbers, `latin` + `persian`,
  mixed direction, URLs, punctuation, **PDF + Markdown + DOCX + HTML + Reconstructor**, CLI.
- **Source translation quality on sample is poor** (local `qwen2.5:3b` P3 output; P4 `needs_review`
  on some chunks; we previously recorded real check counts). We do **not** claim output translation
  accuracy; rendering is checked independently.
- **Synthetic** sample; no human Persian reference; no real benchmark; **human visual checklist
  pending user**.

## Problems / risks

- **WeasyPrint 70 CSS limits:** `unicode-bidi: isolate/embed`, CSS `dir`, CSS `lang`, `word-break:
  break-word` unsupported; using `dir` attributes + WeasyPrint bidi + `overflow-wrap`. **Human bidi
  edge cases** (nested mixed runs, punctuation at direction boundaries) need visual review.
- **Can't view images in this environment.** Verification used PDF text + HTML + bbox + content
  checks; **no claim of visual review.**
- **Font variant** vendored Vazirmatn UI NL (Persian); reduced Latin; full Vazirmatn optional.
- **Footnote** rendering in place; marker re-linking not perfect.
- **TOC** page targeting works; `leader`; huge leader output in plain text extraction but rendered
  dot-leader output; visual check pending.
- **DOCX** is a minimal OOXML fallback (no images embedding, no perfect numbering); not claimed
  full-fidelity. **Markdown** no embedded images/metadata polish.
- **No pandoc / python-docx** in sandbox; implemented self-contained DOCX instead; **no new
  dependency**.
- **Rendering restores placeholders**; P4 can flag placeholder breaks before render. **Broken** output
  is rendered honestly + `placeholders_unresolved`, not hidden.
- **P5 doesn't fix translation quality**; P4 retry/review first.

## Decisions

- **ADR-0023.** Key: HTML+CSS+WeasyPrint; RTL/LTR; embedded Vazirmatn OFL; font fallback; print
  CSS; TOC `target-counter` + `leader` + page `counter`; `persian` digit; placeholder rendering;
  translated tables; per-cell P4; append-only sources; `format`; `Reconstructor`. Reuses
  **ADR-0009** (digit policy + Vazirmatn + Latin-preserved default), **ADR-0021** P3 RTL spike,
  **ADR-0022** P4 validation + placeholders + tables, **ADR-0003** config.

## Needed from me

1. **Human visual checklist** on `docs/phase-5-sample.pdf` + `docs/phase-5-rtl-checklist.md`; share
   screenshots / notes.
2. Confirm **Persian vs Latin digits**, **font**, **page size**, **TOC**, final `needs_review`.
3. Optional real 10-page + complex (tables/images/two-column) PDFs + human Persian references.

## Proposed next step

**Phase 6 Full-Scale Validation:** run 300+ pages end-to-end; report time, tokens, cost, retries,
failures, review count; per-document (not single-sample) results; fix perf + bottlenecks; tune chunk
size/prompt/glossary on **human golden set** (Phase-4 scaffold + baseline); user docs.
