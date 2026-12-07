# Phase-7 Layout-Preserving vs Baseline Comparison

**Honesty:** Rendering + retention metrics only. **No translation accuracy claim** without human Persian
references. **Source sample:** `samples/benchmarks/synthetic-digital-10p.pdf` (clearly-labeled synthetic
10-page; not real benchmark; no images; poor local LLM translation quality recorded in P4/P5).

## What was run

```bash
pdferry build samples/benchmarks/synthetic-digital-10p.pdf --format pdf --output /tmp/phase7-standard.pdf
pdferry build samples/benchmarks/synthetic-digital-10p.pdf --format layout-pdf --output /tmp/phase7-layout.pdf
python scripts/compare_baseline.py samples/benchmarks/synthetic-digital-10p.pdf \
  /tmp/phase7-standard.pdf /tmp/phase7-layout.pdf --out docs/phase-7-baseline-metrics.json
```

**Metrics** `scripts/compare_baseline.py`. Source content retention + rendering checks. `chrf` + `COMET`
separate P4/P6 scoring; not accuracy here.

## pdf2zh / BabelDOC baseline

**NOT run / no outputs.** Phase-0 recorded actual attempts; pdf2zh + BabelDOC could not produce output
in this sandbox (blocked assets; no cloud key; CPU; install/lib issues; see `docs/baseline.md`,
`docs/decisions.md` ADR-0007/0008). **No Docker images downloaded** per user. We don't fabricate
pdf2zh/BabelDOC outputs.

- `pdf2zh_baseline`: `null`; not provided; can't produce in sandbox; not downloaded.
- `babeldoc_baseline`: `null`; not provided; can't produce in sandbox; not downloaded.

If you provide `pdf2zh.pdf` + `babeldoc.pdf`, run `compare_baseline` with those outputs; scoring then
compares rendering + retention, not accuracy unless human references are added.

## Results (actual outputs; synthetic; NOT quality)

| Output | Pages | Size | Images | Vazirmatn | Persian letter ratio | Source number preservation | Source URL preservation |
|---|---:|---:|---:|---|---:|---:|---|
| **standard Phase-5 PDF** | 3 | 157902 | 0 | yes | 0.9599 | 0.2222 | `null` (no source URLs) |
| **layout-preserving Phase-7 PDF** | 10 | 256731 | 0 | yes | 0.9926 | 0.0 | `null` (no source URLs) |

**Source:** 10 pages; `text_chars=5452`; `images=0`; `source_numbers=9` (incl. extraction artifacts);
`source_urls=0`. **Output pages** don't equal source pages unless layout-preserving mode.

**Interpretation honestly:** Layout-preserving PDF preserves **page count + original blocks + images +
positions where possible**; on this real P3 sample, **all pages used per-page standard fallback** because
chunks aren't one-translated-chunk-per-renderable-element + not every renderable element has translation
+ multi-element + P3/P4 `needs_review`. Number preservation failures in this table reflect **already
missing numbers in translation output**, not rendering loss on clean tests.

**Unit-tested on constructed per-element pages:**
- original bbox text removed + translated text inserted
- original image + position preserved
- image-only pages preserved
- headings + paragraphs + single list items + footnotes + captions
- LTR + RTL + mixed English + URLs + punctuation + numbers
- per-block original `font_name`, `font_size`, `line_spacing`
- **auto-shrink** `insert_htmlbox(scale_low=min_font_scale)`, `auto_scaled_down`, `overflow_failed`
- per-page **standard fallback** `multi-element`, `missing`, `overflow`, rendering error + **original
  copy last resort** recorded.
- `layout.json` + `layout_report.json`.

**Known limitations** `reconstruction/layout_preserving.py`.
