**English** | [简体中文](README.zh-CN.md)

# FCR 2.0.6 (MixAI 2.0.6) · source runnable demo

> A local-first **rule engine + small-model sub-agents** workbench.
> **The model only translates natural language into labels/fields; the verdict is made by 87 deterministic rules.**
> version: core **2.5.0** / contract 1.0.3 / engine 0.2.5 / schema 1.0.0 · 2026-12-20

## Architecture first

📄 **[MixAI 2.0.6 — Architecture Overview (PDF, 12 pages, Chinese)](架构/MixAI-2.0.6-架构总览.pdf)** — four layers, base model / sub-agent binding, three chains (perception → decision → output), two local base models and four modes, output chain and verdict record v1, label dictionary, **the 2.5.0 "Read document" entry**, API and evaluation.

Also read:

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [English](docs/ARCHITECTURE.en.md) — mechanism-level notes (fields, state, API shapes, failure semantics)
- [docs/known-issues.md](docs/known-issues.md) · [English](docs/known-issues.en.md) — known issues, newest first
- [docs/CHANGES-2.0.6.md](docs/CHANGES-2.0.6.md) · [中文](本次改动-FCR2.0.6.md) — what changed in this release, and how to roll back
- [验收/README.md](验收/README.md) — acceptance scripts, annotation spec, a 140-item labeled set and evaluation reports (re-runnable; Chinese)

> Gitee mirror / releases: <https://gitee.com/shuntian-deng/FCR2.0.6>

## New in 2.5.0: Read document

Workbench sidebar **02 读文档 (Read document)**: upload PDF / DOCX / TXT / MD → local parsing (PDF via pypdf; DOCX via zip+XML) → a 4B model pre-fills **12 field candidates**, each with a **verbatim quote + page number** (a quote must literally occur in the chunk or it is dropped) → you confirm → write to `cases` → the existing 87 rules judge.

- New API: `POST /api/docs/upload`, `GET /api/docs`, `GET /api/docs/<id>`, `POST /api/docs/extract`, `POST /api/docs/delete`
- New module: `src/mixai/docs.py`; new panel `02 读文档`
- Not changed: engine / pipeline / runner / rules / ui_shapes. The model only extracts fields; the verdict only comes from rules.
- Limits: no OCR for scanned PDFs; first 8 chunks only; field candidates only (claims/evidence extraction is v1).

## What this demo contains

| Path | What |
|---|---|
| `src/mixai/` | Backend: `app` · `pipeline` · `runner` · `docs` (read document) · `engine/` · `rules/` · `ops/` · `db/` · `dlc/` · `pack/` · `cli/` |
| `packs/sci-camp/` | Content pack: 87 rules, 4 business tables, 5 sub-agents, `modes.json` (four modes), `labels.json`, `ops.lock` |
| `界面/` | Eight panels (UI text is Chinese): Ask · Read document · Content pack · Rule editor · Data · Run · Capabilities · Diagnostics |
| `规则工坊/` | Two single-file rule editors + `标签词典.html` (label dictionary editor) |
| `dlc/qwen4b/` | 4B upgrade pack **manifest** (no weights) |
| `models/MODEL.lock` | Base-model fingerprint (no `.gguf`) |
| `样例文档/` | A sample ML experiment design (DOCX) for upload tests |
| `验收/` | verify.ps1 (A1–A16), smoke, batch_eval.py, annotation spec, label sets 20/140, evaluation reports |

## What this demo does NOT include (on purpose)

- **No model weights** (0.8B 833 MB, 4B 3.03 GB), **no bundled Python runtime**, **no llama-server binaries**;
- So this repository is **not runnable by double-click**. To run: use the deliverable package, or bring your own Python 3.12 + `llama-server` (build 12864) and put weights under `models/`.

## Design invariants

1. **Base model / sub-agent separation** (母体/子体): a base model is a read-only GGUF + inference contract; a sub-agent is prompt/decoding/guard/binding and carries no weights.
2. **Rules ≠ database**: rules are `rules/*.json` text (diffable, reviewable); SQLite stores only records and run traces.
3. **Data never leaves this machine**: inference goes through a local `llama-server`; there is no remote-API path.
4. **Verifiable, auditable**: every verdict carries `verdict_code / steps / confidence_source / mode / tier_used`; `runs` + `steps` can be replayed.
5. **Layers talk only through HTTP and files**: interface / role / engine / content layer.

## Key numbers (measured locally)

| Item | Value |
|---|---|
| 0.8B, one call / memory | 0.52 s / 1.25 GB |
| 4B, one call / memory | 1.7–2.1 s (long output 3.2–5.5 s) / 4.72 GB |
| both resident | 5.97 GB |
| 140-item evaluation, acc_ok | fast 0.426; quality 0.908; dictionary+examples **0.941** |
| Read document (4B) | 448-char DOCX: 1 chunk, ~46–58 s, 12/12 fields |

## Version lineage

| Version | Repo / tag | Notes |
|---|---|---|
| FCR 1.0 / 1.1 | `shuntian-deng/fcr` | rule-pack format + JS reference engine + domain packs |
| 2.0.0-beta / 2.0.0 | `shuntian-deng/fcr-mix-ai` | Python rewrite; rules / operators / small model (three layers) |
| 2.0.2 / 2.0.3 | `shuntian-deng/mixai` | productization, 0.8B sub-agent, rule workshop |
| 2.0.4 / 2.1.x / 2.2.0 | internal rounds (no separate tag) | measured confidence, single process + DLC, four layers and four modes |
| **2.3.0** / FCR2.0.4 | tag `v2.3.0` | output chain (verdict record v1), label dictionary, verdict_code |
| **2.4.0** / FCR2.0.5 | tag `v2.4.0` | labeled set 140, dictionary examples in the prompt, switchable bound_to check |
| **2.5.0** / FCR2.0.6 | tag `v2.5.0` | Read document: PDF/Word → 12 field candidates (with quotes) → human confirm → existing rules |

## License

MIT — see [LICENSE](LICENSE). Third-party components (Qwen models, llama.cpp, pypdf, …): sources and licenses in [NOTICE.md](NOTICE.md) and [NOTICE.en.md](NOTICE.en.md).

*(This repository is a source-only demo. The Chinese UI and Chinese architecture documents are original; English translations are provided for the main documents.)*