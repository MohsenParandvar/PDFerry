# Baseline: PDFMathTranslate (pdf2zh) + BabelDOC

Roadmap section 3 ("Baseline First"). Goal: test existing layout-preserving PDF→PDF
translators on the **same 10 sample pages**, record quality/speed/cost/failure modes,
and set a quality bar our pipeline must beat.

**Honest status of this environment:** no user-supplied benchmark PDFs; no cloud LLM
key; no GPU; several external hosts blocked. We tested on our **clearly-labeled
synthetic** 10-page sample `samples/benchmarks/synthetic-digital-10p.pdf`, plus a
local **Ollama 0.40.16** server at `http://127.0.0.1:11434` with chat model
`qwen2.5:3b` (Q4_K_M, CPU) as the translation backend. No cost applies (local). No
claim is made about real-world quality on real documents. Nothing below is a
fabricated number; everything was actually run. Artifacts in `docs/baseline-artifacts/`.

Sample: `synthetic-digital-10p.pdf`, 10 pages, ~5.4k extracted chars, English→Persian (`fa`).

---

## PDFMathTranslate (pdf2zh) 1.9.11

**Install:** works, but in this sandbox needed two version pins (stock install fails
to import):

```bash
pip install pdf2zh
pip install 'tencentcloud-sdk-python-tmt==3.0.1330'   # stock 3.1.129 lacks TextTranslateRequest
pip install 'bitstring==4.1.2'                          # stock 5.0.0 renames BitStream -> Reader
```

**Runtime:** prints harmless `not in git repo`. Requires a **DocLayout-YOLO ONNX
model** (`doclayout_yolo_docstructbench_imgsz1024.onnx`, ~75 MB). It is downloaded
from HuggingFace at runtime; **huggingface.co / hf-mirror.com were blocked here**,
so initially it failed with `httpcore.ReadTimeout`. After the model was cached at
`~/.cache/babeldoc/models/`, layout parsing proceeded.

**Translation test:** `pdf2zh sample.pdf -li en -lo fa -s google -o out`. The Google
service path **timed out (>240 s, no output)**; `-s ollama` (`OLLAMA_HOST`,
`OLLAMA_MODEL=qwen2.5:3b`) routes through BabelDOC (below). **No output PDF produced
in this sandbox.** pdf2zh itself pins an old Tencent SDK; quality/speed on a real
document could not be measured here.

**Verdict:** promising layout-preserving tool, but **not runnable end-to-end in this
network-restricted, no-key environment**. Record-only.

## BabelDOC 0.2.33 (also pulled by pdf2zh)

**Install:** `pip install babeldoc`, plus `bitstring==4.1.2` (re-pin; installing
babeldoc re-upgrades bitstring to 5.0.0 and breaks `BitStream`).

**Bugs encountered in this sandbox (stock package):**
1. `AttributeError: 'Namespace' object has no attribute 'translate'` — argparse never
   defines `--translate`; workaround: pass `--openai`. (Real bug in 0.2.33.)
2. `ValueError: The binary mode of fromstring is removed, use frombuffer instead` —
   `np.fromstring(pix.samples, np.uint8)` in `babeldoc/docvision/doclayout.py:283`
   vs numpy 2.x. Downgrading numpy breaks `ml_dtypes` (compiled vs numpy 2). **For
   baseline measurement only**, I patched the throwaway venv:
   `np.fromstring(...) -> np.frombuffer(...)`. (Our own pipeline does not use BabelDOC.)
3. Font + ONNX assets downloaded from HuggingFace; blocked initially; ONNX cached.

**Translation test (working local backend):**
`babeldoc --files sample.pdf --lang-in en --lang-out fa --output out --openai \
--openai-api-key none --openai-base-url http://127.0.0.1:11434/v1 \
--openai-model qwen2.5:3b`

**Results (real):**
- **1 page** (`--pages 1`): `exit=0`, **~10 s**, produced `*.fa.mono.pdf` +
  `*.fa.dual.pdf`, output page count 10 (only page 1 translated), ~5.6k extracted
  chars in output. `openai translate call count` then caching on re-run.
- **10 pages** on CPU with a 3B model: **>300 s, no output** in the time budget
  (slow, not failed). Translation-call count not finalized.
- **Quality finding:** `lang-out fa` requested, but the tiny `qwen2.5:3b` emitted
  **Indonesian**, not Persian (extracted output begins "Biblioteca publik adalah
  mesin kecil..."). This is a **model-capacity/prompting** limitation of the 3B
  local model, not proven to be a BabelDOC defect; a stronger model would likely fix
  it. (Rendered page not viewable in this model; verified via text extraction.)
- Layout retention could not be visually verified (no image viewing in this model).

**Cost:** local Ollama → no per-token cost. Speed on CPU is the bottleneck.

## Conclusion / what to change

- pdf2zh + BabelDOC are strong layout-preserving baselines but, **in this sandbox**,
  are blocked by (a) network-restricted asset downloads, (b) no cloud key,
  (c) slow CPU + 3B model, (d) two install/version bugs (tencentcloud, bitstring,
  numpy `np.fromstring`, `args.translate`).
- Our pipeline targets **readable reflowed Persian + RTL**, not pixel layout
  (roadmap says layout-preserving is a separate later phase, Phase 8), and adds
  per-chunk validation + glossary + TM that pdf2zh/BabelDOC lack.
- **What you would change to actually run the baseline:** provide a stronger Qwen
  (e.g. `qwen2.5:7b`+ or DashScope `qwen-plus` / OpenRouter), a GPU, and allow
  egress to huggingface.co; then re-run on **real** public-domain benchmarks
  (digital / scanned poor+good / complex-two-column-tables-formulas) and compare
  extracted-text fidelity + RTL rendering + speed. Currently **no real quality
  number can be reported.**
