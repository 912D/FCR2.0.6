# Changes in this release (FCR2.0.6 / core 2.5.0) — Read document

> English translation of [本次改动-FCR2.0.6.md](../本次改动-FCR2.0.6.md); the Chinese original prevails if wording differs.

> Baseline: FCR2.0.5 (core 2.4.0). This release adds only one layer, the "document entry": upload PDF / Word → local parsing → the model pre-fills field candidates (with verbatim quotes) → a human confirms → write to `cases` → the existing rules judge. **The four-layer structure, the three chains, the rule/database separation, and "the model only translates" are unchanged in every respect.**

## 1 New "Read document" panel (sidebar 02, after Ask 01)

- Upload `.docx / .pdf / .txt / .md` (≤ 20 MB; for legacy `.doc`, save as `.docx`).
- Parsing: PDF uses `pypdf` 6.21.4 (pure Python, already bundled at `runtime\python\Lib\site-packages\pypdf`, with its BSD license notice retained); DOCX reads paragraphs with the standard-library zip + `word/document.xml`; TXT/MD are read directly. **Entirely local; nothing leaves this machine.**
- Chunking: each chunk ≤ 1100 characters, at most 8 chunks (any excess is noted in the UI as the number of unprocessed chunks). Chunks carry a page number (the original PDF page number; DOCX uses 1 throughout).
- Model pre-fill: `ProviderManager.infer(capability="extract")`, with sub-agent id `doc_extract` (the prompt is in `docs.EXTRACT_SYSTEM` and does not occupy a content-pack agents file).
  It extracts **12 fields**: goal_type, modality, metric, task_use, sample_unit, n_eff, prior, leakage, benchmark_level, split_rule, delivery, data_provenance.
- Each candidate must be `{value, quote, page}`; `quote`, with whitespace removed, must appear verbatim in that chunk's text, otherwise it is dropped (counted in `dropped_unquoted`).
- UI: a table with one row per field — field, candidate value (editable), "verbatim quote · page"; multiple candidates are offered as a dropdown. At the bottom, "Write to cases and run rules" → `POST /api/records` → `POST /api/run` → shows verdict / missing_inputs / red_flags / required_checks / next_action.
- The model is only used to see "what the document says"; **the verdict comes only from the 87 rules**, and no new decision logic was added.

## 2 New APIs (all in the existing `_Handler`, same shape as the /api/records set)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/docs/upload` | `{name, data_b64}` → parse locally, save to `<数据目录>/packs/documents/<doc_id>.json` |
| GET | `/api/docs` | Document list (without full text) |
| GET | `/api/docs/<id>` | One document (pages + extraction) |
| POST | `/api/docs/extract` | `{id, provider?}` → run 4B extraction synchronously, return `extraction{}` and write it back to the document |
| POST | `/api/docs/delete` | `{id}` delete |

New module `src/mixai/docs.py` (parsing / chunking / extraction / storage), plus five `AppState.doc_*` methods and routes in `app.py`. **engine / pipeline / runner / rules / ui_shapes were not touched.**

## 3 Measurements (local machine, qwen4b)

- `parse_document`: an 11-page architecture PDF → 9638 characters, 11 pages, 8 chunks (another 7 chunks unprocessed, noted in the UI); the DOCX sample → 448 characters, 1 chunk.
- DOCX sample 《基于深度学习的工业表面缺陷检测研究方案》 ("Research Plan for Deep-Learning-Based Industrial Surface Defect Detection"):
  - All 12 extracted fields hit (goal_type=classification, modality=image, n_eff=1200, leakage=none, benchmark_level=L1, split_rule=…, delivery=…, data_provenance=…), each with a verbatim quote and page number;
  - 1 chunk, 1 call, 46–58 seconds (4B generation); dropped_unquoted=0.
  - Written to cases (id 2) → `/api/run` → **verdict=可进基线** (may enter the baseline), missing_inputs empty, red_flags empty (2 required_checks).
  - In the previous version, if only 10 fields were extracted (missing delivery/data_provenance), the verdict was 信息不足 (insufficient information) — it passes after the 12 fields are added.
- A headless Edge screenshot confirmed the new panel renders: sidebar 01 Ask / 02 Read document / 03 Content pack … / 08 Diagnostics panel; the upload card and recent-uploads list are fine.

## 4 Known boundaries (v0)

- Scanned PDFs (no text layer) are not OCR'd; they report `NO_TEXT_LAYER` directly.
- Only the first 8 chunks are processed; longer documents need to be supported later (more chunks / stepwise).
- Only "field candidates" are extracted; claims/evidence are not extracted automatically (that is v1).
- The **current default provider** is used; to use 4B, first switch to qwen4b in the Capabilities panel (the API can pass `provider: "qwen4b"`).
- Extraction is a synchronous HTTP request that can take from tens of seconds to a few minutes; do not close the page midway.
- Document files are stored in `<数据目录>/packs/documents/` (v0 has no delete button; `/api/docs/delete` is available).
