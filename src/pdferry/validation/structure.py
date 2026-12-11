"""Deterministic document-level structural validation (Phase 5).

Chunk-level checks (validation/checks.py) compare one source chunk against one
translation. This module validates the *intermediate representation* instead:
chunks must reference real elements, cover the chunkable elements, and preserve
the original element order and chunk/element identity.

Document-order invariant: walking the chunks in sequence and, within each
chunk, `element_ids` in their listed order, the referenced elements' positions
`(page_number, order)` must be non-decreasing across chunk boundaries (error).
Ordering *within* one chunk is metadata only - it never changes the rendered
block order - so a mismatch there is a warning. Equal positions are legal: one
oversized paragraph split into consecutive chunks shares its element id, so an
element may legitimately appear in several chunks (duplicate coverage by
design; coverage counts it once).

Severity: fatal issues (`element_id`, `duplicate_element_id`,
`element_reference`, `element_coverage`, cross-chunk `element_order`, duplicate
`chunk_id`) make the build report `structure_errors > 0` (CLI exits non-zero);
warnings are informational. Results are reported in `build_report.json` only -
never in document content.
"""

from __future__ import annotations

from typing import Any

from .base import ValidationIssue

# element types that must be represented by chunks (headers/footers are
# intentionally stripped before translation; non-prose travels as placeholders
# but still appears in chunk.element_ids)
_REQUIRED_TYPES = {
    "paragraph",
    "heading",
    "list_item",
    "caption",
    "footnote",
    "reference",
    "table",
    "formula",
    "code",
    "figure",
}

# The chunker always puts non-prose into chunks as placeholders, even when
# `translatable` is false (chunking/chunker.py: NON_PROSE branch runs before
# the translatable guard) - so figures/tables/formulas/code with a payload are
# required. Prose is chunked only when `translatable` is true; header/footer
# and reference elements (translatable=false) are skipped by the chunker and
# must therefore NOT be required here, or every References section would be a
# false "missing element" error.
_NON_PROSE_TYPES = {"table", "formula", "code", "figure"}


def _el_pos(el: dict[str, Any]) -> tuple[int, int] | None:
    """Document position `(page_number, order)`, or None when missing/malformed.

    Unknown positions are skipped by the order checks rather than defaulted to
    `(0, 0)`, which would falsely report "goes backwards".
    """
    try:
        return (int(el.get("page_number")), int(el.get("order")))
    except (TypeError, ValueError):
        return None


def verify_document_structure(
    chunks: list[dict[str, Any]],
    elements: list[dict[str, Any]],
) -> list[ValidationIssue]:
    """Validate chunk <-> element structural integrity. Deterministic; no LLM.

    Checks (severity):
    - chunk_identity: duplicate chunk_id -> error; chunk referencing no
      elements -> warning
    - element_id: element without an id -> error (it can neither be
      referenced nor covered; never folded silently into coverage as ""/"None")
    - duplicate_element_id: same id twice in the input list -> error (first
      occurrence wins for reference resolution, no overwrite)
    - element_reference: chunk references a missing/unknown id -> error
    - element_coverage: a required element absent from every chunk -> error
      (mirrors the chunker: non-prose always travels as a placeholder and is
      required when it has text/table/image_path - a figure with an image but
      no translatable text IS required because rendering needs its placeholder
      in a chunk; prose is required only when translatable and non-empty)
    - element_order: cross-chunk order backwards -> error; within-chunk order
      -> warning; unknown/missing positions skipped (see module docstring)
    - chunk_kind: heading/list chunk pointing at another element type -> warning
    """
    issues: list[ValidationIssue] = []
    elements_by_id: dict[str, dict[str, Any]] = {}
    for idx, el in enumerate(elements):
        raw_id = el.get("id")
        eid = str(raw_id) if raw_id is not None else ""
        if not eid.strip():
            issues.append(
                ValidationIssue(
                    check="element_id",
                    message="element has no id",
                    detail={"element_index": idx, "type": str(el.get("type") or "")},
                )
            )
            continue
        if eid in elements_by_id:
            issues.append(
                ValidationIssue(
                    check="duplicate_element_id",
                    message="duplicate element id in elements list",
                    detail={"element_id": eid},
                )
            )
            continue  # keep the first occurrence; never silently overwrite
        elements_by_id[eid] = el

    # ---- chunk identity ----
    seen: set[str] = set()
    for idx, chunk in enumerate(chunks):
        cid = str(chunk.get("chunk_id") or f"#{idx}")
        if cid in seen:
            issues.append(
                ValidationIssue(
                    check="chunk_identity",
                    message="duplicate chunk_id",
                    detail={"chunk_id": cid},
                )
            )
        seen.add(cid)
        if not (chunk.get("element_ids") or []):
            issues.append(
                ValidationIssue(
                    check="chunk_identity",
                    severity="warning",
                    message="chunk references no elements",
                    detail={"chunk_id": cid},
                )
            )

    # ---- element references ----
    for chunk in chunks:
        cid = str(chunk.get("chunk_id") or "")
        for raw in chunk.get("element_ids") or []:
            eid = str(raw) if raw is not None else ""
            if not eid.strip():
                issues.append(
                    ValidationIssue(
                        check="element_reference",
                        message="chunk references element with missing id",
                        detail={"chunk_id": cid},
                    )
                )
            elif eid not in elements_by_id:
                issues.append(
                    ValidationIssue(
                        check="element_reference",
                        message="chunk references unknown element",
                        detail={"chunk_id": cid, "element_id": eid},
                    )
                )

    # ---- element coverage (mirrors the chunker's inclusion rules) ----
    covered: set[str] = set()
    for chunk in chunks:
        for raw in chunk.get("element_ids") or []:
            eid = str(raw) if raw is not None else ""
            if eid:
                covered.add(eid)
    missing: list[str] = []
    for el in elements:
        raw_id = el.get("id")
        eid = str(raw_id) if raw_id is not None else ""
        if not eid.strip():
            continue  # malformed id already reported as `element_id`
        if el.get("type") not in _REQUIRED_TYPES:
            continue
        if not (el.get("text") or el.get("table") or el.get("image_path")):
            continue
        if el.get("type") not in _NON_PROSE_TYPES and not el.get("translatable", True):
            continue  # prose the chunker skips (header/footer/reference)
        if eid not in covered:
            missing.append(eid)
    if missing:
        issues.append(
            ValidationIssue(
                check="element_coverage",
                message="required elements not present in any chunk",
                detail={"n_missing": len(missing), "element_ids": missing[:50]},
            )
        )

    # ---- element order across the chunk sequence ----
    # Concatenated element order must be non-decreasing across chunk
    # boundaries; equal positions are legal (oversized paragraph split across
    # consecutive chunks shares its element id). Positions that are missing or
    # malformed are skipped, never defaulted to (0, 0).
    last_pos: tuple[int, int] | None = None
    last_chunk: str | None = None
    for chunk in chunks:
        cid = str(chunk.get("chunk_id") or "")
        chunk_pos: list[tuple[int, int]] = []
        for raw in chunk.get("element_ids") or []:
            eid = str(raw) if raw is not None else ""
            el = elements_by_id.get(eid)
            if el is None:
                continue
            pos = _el_pos(el)
            if pos is None:
                continue
            chunk_pos.append(pos)
            if last_pos is not None and pos < last_pos:
                issues.append(
                    ValidationIssue(
                        check="element_order",
                        message="chunk element order goes backwards in the document",
                        detail={
                            "chunk_id": cid,
                            "previous_chunk_id": last_chunk,
                            "position": list(pos),
                            "previous_position": list(last_pos),
                        },
                    )
                )
                break
        if chunk_pos:
            # within one chunk, elements must also be in original order
            if chunk_pos != sorted(chunk_pos):
                issues.append(
                    ValidationIssue(
                        check="element_order",
                        severity="warning",
                        message="elements inside a chunk are not in original order",
                        detail={"chunk_id": cid},
                    )
                )
            last_pos = max(chunk_pos)
            last_chunk = cid

    # ---- chunk kind vs first element type ----
    for chunk in chunks:
        kind = str(chunk.get("kind") or "")
        ids = [str(e) for e in chunk.get("element_ids", []) or []]
        if not ids or kind not in ("heading", "list"):
            continue
        first = elements_by_id.get(ids[0])
        if first is None:
            continue
        expected = "heading" if kind == "heading" else "list_item"
        if first.get("type") != expected:
            issues.append(
                ValidationIssue(
                    check="chunk_kind",
                    severity="warning",
                    message="chunk kind does not match its first element type",
                    detail={
                        "chunk_id": str(chunk.get("chunk_id") or ""),
                        "kind": kind,
                        "element_type": str(first.get("type")),
                    },
                )
            )
    return issues


def format_structure_issues(issues: list[ValidationIssue]) -> list[str]:
    """Compact string form for build_report.json."""
    out: list[str] = []
    for i in issues:
        line = f"[{i.severity}] {i.check}: {i.message}"
        if i.detail:
            line += f" ({i.detail})"
        out.append(line)
    return out


__all__ = ["format_structure_issues", "verify_document_structure"]
