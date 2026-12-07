#!/usr/bin/env python3
"""Build the Phase-4 GOLDEN SET scaffolding.

Creates `samples/golden/`:
  - `source/synthetic-golden-24p.pdf`  clearly-labeled SYNTHETIC 24-page source
  - `references/manual/`               for human-curated Persian references (empty;
                                       see README). NOT auto-generated; we never
                                       fabricate "manual reference" translations.
  - `references/checklists/`           auto-generated fact checklists per page
                                       (numbers, URLs, lists, glossary terms) for
                                       checklist scoring when full human Persian
                                       references are unavailable. Clearly labeled.
  - `glossary.csv`                     golden terminology for compliance scoring
  - `manifest.json`

Evaluation: `scripts/evaluate_golden.py`.

The synthetic source is NOT a real benchmark document; per instructions, results
on synthetic data are not claims of real-world quality. For a true golden set,
replace source pages + add human Persian references per chunk/page.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf as fitz

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"
SOURCE_DIR = GOLDEN / "source"
REF_MANUAL = GOLDEN / "references" / "manual"
REF_CHECKLISTS = GOLDEN / "references" / "checklists"

N_PAGES = 24

GLOSSARY_TERMS = [
    ("library", "کتابخانه"),
    ("reader", "خواننده"),
    ("glossary", "واژه‌نامه"),
    ("validation", "اعتبارسنجی"),
    ("placeholder", "نگهدارنده"),
    ("translation", "ترجمه"),
    ("chapter", "فصل"),
    ("appendix", "پیوست"),
    ("PyMuPDF", "PyMuPDF"),  # proper noun kept
    ("URL", "URL"),  # acronym kept
]

PAGE_BODY = (
    "The library in district {n} opened in {year}. Visit https://example.com/golden/{n} "
    "for current hours. Readers borrowed {books} books during the spring term, and the "
    "validation report shows a {pct}.50 percent completion rate. The chapter glossary "
    "lists placeholders, translation notes, and an appendix of sample URLs. Staff verified "
    "that PyMuPDF extracted every heading, paragraph, list, number, and URL correctly. "
    "Nothing was omitted; no summary replaced the original meaning. Readers received a "
    "careful translation of chapter {n}, reviewed line by line against the source."
)

LIST_ITEMS = [
    "Register online with a valid card",
    "Choose up to {books} books for pickup",
    "Return loans within {n} weeks",
    "Report damaged pages to staff",
]


def make_golden_set(out_dir: Path | None = None, n_pages: int = N_PAGES) -> Path:
    out_dir = out_dir or GOLDEN
    source_dir = out_dir / "source"
    ref_manual = out_dir / "references" / "manual"
    ref_checklists = out_dir / "references" / "checklists"
    source_dir.mkdir(parents=True, exist_ok=True)
    ref_manual.mkdir(parents=True, exist_ok=True)
    ref_checklists.mkdir(parents=True, exist_ok=True)
    (ref_manual / ".gitkeep").write_text("", encoding="utf-8")

    pdf_path = source_dir / "synthetic-golden-24p.pdf"
    checklists: list[dict] = []

    doc = fitz.open()
    for i in range(1, n_pages + 1):
        n = i
        year = 1990 + i
        books = i * 3
        pct = i
        page = doc.new_page()
        title = f"Chapter {i}: Golden Section {i}"
        body = PAGE_BODY.format(n=n, year=year, books=books, pct=pct)
        page.insert_text((72, 72), title, fontsize=16)
        # wrap body into lines
        words = body.split()
        lines: list[str] = []
        cur = ""
        for w in words:
            if len(cur) + len(w) + 1 > 95:
                lines.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            lines.append(cur)
        y = 104
        for line in lines[:14]:
            page.insert_text((72, y), line, fontsize=10)
            y += 13
        y += 8
        page.insert_text((72, y), "Required steps:", fontsize=11)
        y += 16
        for item_t in LIST_ITEMS:
            page.insert_text((90, y), "- " + item_t.format(n=n, books=books), fontsize=10)
            y += 14

        checklists.append(
            {
                "page": i,
                "title": title,
                "numbers": [str(year), str(books), f"{pct}.50", str(i)],
                "urls": [f"https://example.com/golden/{i}"],
                "list_items": [t.format(n=n, books=books) for t in LIST_ITEMS],
                "glossary_source_terms": [
                    s for s, _ in GLOSSARY_TERMS if s.casefold() in body.casefold() or s in title
                ],
                "synthetic": True,
            }
        )

    doc.save(str(pdf_path))
    doc.close()

    (out_dir / "glossary.csv").write_text(
        "source,target,type,do_not_translate,frequency,note,approved\n"
        + "\n".join(
            (
                f"{s},{t},terminology,false,1,golden,true"
                if s != t
                else f"{s},{t},proper_noun,true,1,golden,true"
            )
            for s, t in GLOSSARY_TERMS
        )
        + "\n",
        encoding="utf-8",
    )
    for c in checklists:
        (ref_checklists / f"page_{c['page']:02d}.json").write_text(
            json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    (ref_checklists / "README.md").write_text(
        "AUTO-GENERATED fact checklists per synthetic page. These are NOT human Persian "
        "references; they let the evaluation score checklist compliance (numbers, URLs, "
        "list counts, placeholders, glossary) when full human references are unavailable.\n",
        encoding="utf-8",
    )
    manifest = {
        "n_pages": n_pages,
        "source_pdf": str(pdf_path.relative_to(out_dir.parent.parent if out_dir.parent.parent else out_dir)),
        "source": "synthetic (generated; clearly labeled; not real benchmark)",
        "references_manual_dir": "references/manual",
        "references_checklists_dir": "references/checklists",
        "glossary_csv": "glossary.csv",
        "language_pair": "English -> Persian",
        "golden_set_goal": "20-30 pages; human Persian references needed for full accuracy scoring",
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return pdf_path


README = """# Phase-4 Golden Set

**Goal:** 20-30 pages, human-reviewed reference translations, used as the fixed
baseline for evaluating prompt / model / glossary / validation changes (roadmap
§9.4; TODO Phase 4). Score with `scripts/evaluate_golden.py`.

## What is in here

- `source/synthetic-golden-24p.pdf` — **SYNTHETIC** 24-page source (generated;
  clearly labeled; NOT a real benchmark document; results are not claims of
  real-world translation quality). Replace with a curated 20-30 page document.
- `references/manual/` — **empty**. Human-curated Persian references go here:
  either `references/manual/<chunk_id>.txt`, `references/manual/page_<n>.txt`,
  or a `references/manual.json` mapping id -> reference text. We do NOT fabricate
  references.
- `references/checklists/` — auto-generated per-page fact checklists (numbers,
  URLs, list items, glossary terms). These score *checklist compliance*, not
  translation accuracy. Clearly labeled synthetic.
- `glossary.csv` — golden terminology (source -> target; `do_not_translate`;
  approved). Point `pdferry prescan --approve` glossary at this, or review it.

## How to evaluate

```bash
python samples/make_golden_set.py                      # build scaffolding + source
pdferry prescan samples/golden/source/synthetic-golden-24p.pdf --no-llm --approve
pdferry translate samples/golden/source/synthetic-golden-24p.pdf
python scripts/evaluate_golden.py <document_dir>       # finds translated_chunks.json
```

`scripts/evaluate_golden.py` reports:

- `validation_pass_rate`, per-check failure counts
- `missing_content_rate` (source paragraphs / list items / numbers / URLs /
  placeholders / glossary targets not present in output)
- `glossary_compliance_rate`
- `number_url_preservation_rate`, `placeholder_integrity_rate`, `structure_rate`
- `truncated_rate`, `empty_rate`, `language_correct_rate`
- `chrf` vs `references/manual` **if** human references are added (simple
  character n-gram F-score; no external package); otherwise `chrf: null`
- `comet` only if the `comet` package + model are available; otherwise `null`
  (recorded honestly)

## Baseline

Automatic-checks baseline recorded in `docs/golden-baseline.md` (real run on the
synthetic set; no human Persian references; no COMET; model + caveats recorded).
"""


def main() -> int:
    pdf_path = make_golden_set()
    (GOLDEN / "README.md").write_text(README, encoding="utf-8")
    print(pdf_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
