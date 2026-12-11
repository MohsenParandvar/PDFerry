"""Optional VLM-OCR extractor (Qwen-VL etc.) behind the same `Extractor` interface.

Renders pages to images and asks an OpenAI-compatible vision model to transcribe
them. Provider-independent; no provider-specific code in core. Requires a vision-
capable model + reachable endpoint + key; otherwise `ExtractorUnavailable`.

No core pipeline dependency on this; it's a swappable extractor.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import httpx
import pymupdf as fitz

from ..models import Document, DocumentMetadata, Element, ElementType, ExtractionMethod, Page, PageType
from ..observability import log_llm_request, llm_context
from .base import Extractor
from .errors import ExtractorUnavailable

_TRANSCRIBE_PROMPT = (
    "Transcribe ALL text in this page image into clean reading order. "
    "Preserve headings, lists, tables (as rows), footnotes, and formulas verbatim. "
    "Do not translate, do not summarize, do not add commentary. "
    'Return JSON: {"blocks":[{"type":TYPE,"text":"..."}]}. '
    "TYPE is one of heading|paragraph|list_item|table|formula|caption|footnote."
)


class VLMOCRExtractor(Extractor):
    name = "vlm"
    version = "1"

    def __init__(
        self,
        *,
        base_url: str | None,
        model: str | None,
        api_key: str | None = None,
        dpi: int = 150,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.api_key = api_key
        self.dpi = dpi
        self.timeout = timeout

    def is_available(self) -> bool:
        return bool(self.base_url and self.model)

    @property
    def supports_ocr(self) -> bool:
        return True

    def extract(self, pdf_path: Path, *, document_id: str, output_dir: Path) -> Document:
        path = Path(pdf_path)
        doc = fitz.open(path)
        pages: list[Page] = []
        seq = 0
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                for i in range(doc.page_count):
                    page = doc.load_page(i)
                    page_no = i + 1
                    pw, ph = page.rect.width, page.rect.height
                    pix = page.get_pixmap(dpi=self.dpi)
                    b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                    payload = {
                        "model": self.model,
                        "temperature": 0.0,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": _TRANSCRIBE_PROMPT},
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                                    },
                                ],
                            }
                        ],
                    }
                    with llm_context(operation="vlm_extract_page", chunk_id=f"page_{page_no}"):
                        t0 = time.monotonic()
                        try:
                            resp = client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
                            resp.raise_for_status()
                            data = resp.json()
                            content = data["choices"][0]["message"]["content"]
                            usage = data.get("usage") or {}
                            log_llm_request(
                                provider="vlm",
                                model=data.get("model", self.model),
                                input_tokens=int(usage.get("prompt_tokens", 0) or 0),
                                output_tokens=int(usage.get("completion_tokens", 0) or 0),
                                duration_seconds=time.monotonic() - t0,
                                success=True,
                            )
                        except Exception as exc:
                            log_llm_request(
                                provider="vlm",
                                model=self.model,
                                input_tokens=0,
                                output_tokens=0,
                                duration_seconds=time.monotonic() - t0,
                                success=False,
                                error=f"{type(exc).__name__}: {exc}",
                            )
                            raise ExtractorUnavailable(f"VLM-OCR failed on page {page_no}: {exc}") from exc
                    blocks = _parse_blocks(content)
                    els: list[Element] = []
                    for blk in blocks:
                        seq += 1
                        etype = _map_type(blk.get("type", "paragraph"))
                        els.append(
                            Element(
                                id=f"el_{seq:06d}",
                                document_id=document_id,
                                page_number=page_no,
                                order=len(els),
                                type=etype,
                                text=str(blk.get("text", "")).strip(),
                                bbox=None,
                                confidence=None,
                                translatable=etype
                                not in {ElementType.FORMULA, ElementType.CODE, ElementType.FIGURE},
                                extraction_method=ExtractionMethod.VLM,
                            )
                        )
                    pages.append(
                        Page(
                            page_number=page_no,
                            width=pw,
                            height=ph,
                            page_type=PageType.SCANNED,
                            extraction_method=ExtractionMethod.VLM,
                            routing_decision="route=vlm",
                            elements=els,
                        )
                    )
            return Document(
                document_id=document_id,
                source_path=str(path),
                metadata=DocumentMetadata(page_count=doc.page_count),
                page_count=doc.page_count,
                pages=pages,
                extractor=self.name,
                extractor_version=self.version,
            )
        finally:
            doc.close()


def _parse_blocks(content: str) -> list[dict]:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [{"type": "paragraph", "text": content.strip()}]
    if isinstance(data, dict) and isinstance(data.get("blocks"), list):
        return data["blocks"]
    if isinstance(data, list):
        return data
    return [{"type": "paragraph", "text": content.strip()}]


def _map_type(t: str) -> ElementType:
    return {
        "heading": ElementType.HEADING,
        "title": ElementType.HEADING,
        "list_item": ElementType.LIST_ITEM,
        "table": ElementType.TABLE,
        "formula": ElementType.FORMULA,
        "caption": ElementType.CAPTION,
        "footnote": ElementType.FOOTNOTE,
        "code": ElementType.CODE,
    }.get(str(t).lower(), ElementType.PARAGRAPH)
