# What we have done so far

*Last updated: 13 November 2026*

This document sums up where **ffdrive** stands at the Campor × BUILD Hackathon (13–15 November 2026) for Ericsson's *Data Storage Optimization* challenge. The [overview](overview.md) and [requirements](requirements.md) describe the design; the [pitch guide](pitch-numbers.md) maps every capability to the final presentation.

## In short

- **End-to-end local-first MVP is complete (`Stages 0–3`).** Everything runs on a single laptop (`127.0.0.1`) with PostgreSQL 17, OpenSearch 2.18, EmbeddingGemma 2, faster-whisper, PyMuPDF/LibreOffice/qpdf, ffmpeg, Tesseract, and local Ollama models (`nimble:9b-q4_K_M` + `gemma4:e4b-it-qat`). No cloud calls and no data leaves the machine.
- **Multimodal compaction across recordings, decks, PDFs, Office files, and pictures:**
  - **Level A** turns long meeting/talk recordings into structured transcripts (`transcript.vtt`, `content.md`), chapter markers (`chapters.vtt`), speaker-only thumbnails, and deduplicated slides (pointers to existing PDF/PPTX pages or single lossless WebP images).
  - **Level B** adds speech-optimised Opus audio (~9 MB/hour) so talks play in **Watch mode** with synchronized slides.
  - **Level C** shrinks videos (`1440p` → `360p`), high-resolution images, and bloated PDFs while checking page fidelity.
- **Honest storage scanning, 3-scenario projections & compute ROI:**
  - Scans folders as named places (`shared_site`, `personal_drive`, `archive`), detects byte-identical and content-identical duplicates (ignoring harmless PDF metadata timestamps), maps folder sizes in an interactive sunburst **Space map**, and tracks revisions (`Rev A` → `Rev B` → `Rev C`) with slide-by-slide visual diffing.
  - Reports **three clean-up scenarios** (*Duplicates only*, *Balanced clean-up*, *Maximum shrinkage*), separates space waiting in the restorable bin (`data/bin/`) from space permanently purged, includes `ffdrive`'s own package/index footprint, and compares one-time processing compute against annual cloud storage saved (`N5.1`).
- **Governed, reversible clean-up (`UC6`, `UC8`):**
  - Configurable rules (`unchanged_days`, importance score cutoff, protected places, glob patterns) with **non-destructive impact preview** (`Req 6.1`).
  - Owner **Important** locks (`Req 6.2`) that protect critical files and withdraw open marks immediately.
  - Pre-replacement **Owner notices** (`Req 8.10`) with one-click **Keep original** opt-out.
  - Dedicated **Departing person's files** workflow (`Req 8.4`) that proposes deleting only duplicates backed up in shared places while preserving every unique file untouched for handover.
  - Cooling-off periods (7 days for deletions, 30 days for downgrades) plus immediate execution (`Approve & carry out now`), `.ffdrive.html` redirect pointers left in place of deleted copies, and restorable retention in `data/bin/`.
- **Permission-safe hybrid search, grounded Q&A & clean AI export (`UC10`, `UC12`):**
  - Hybrid search fusing exact technical codes (`4490`, `X10`, `115W`), BM25 text, text embeddings, and multimodal slide-image embeddings via Reciprocal Rank Fusion (RRF), with latest-revision superseding and post-retrieval PostgreSQL ACL verification.
  - Grounded answers written strictly from retrieved passages with clickable `[1]` citations into the exact recording timestamp or document page, or an explicit *"Nothing in the files you can open answers this."*
  - One-click and CLI **Clean Data Export** (`JSONL`, `JSON`, `Markdown`) emitting permission-filtered, revision-current, slide-deduplicated passages with full provenance and stripped template footers.
- **Thoroughly verified:** **1,013+ automated tests** across Python (`pytest`: 881 passing fast tests + 6 slow Whisper tests, covering migrations, pipeline, shrinkers, scanner, governance, clean-up, OpenSearch hybrid search, Q&A grounding, 28-question benchmark, clean export, and API/OpenAPI contracts) and React/TypeScript (`vitest`: 15 test suites / 130 passing UI tests + strict `openapi-typescript` build verification).

---

## Architecture & Module Map

```
src/ffdrive/
├── core/          PostgreSQL catalogue, 14 SQL migrations, domain models, structured logging
├── engines/        Clean pluggable interfaces: speech (Whisper), ocr (Tesseract), shrink (ffmpeg/qpdf),
│                  embeddings (EmbeddingGemma 2 / Hash), search_index (OpenSearch), answers (Ollama)
├── processing/    5-step recording pipeline, slide area & frame matching, PDF/PPTX/Office/image ingest,
│                  revision linking & slide-by-slide diffing
├── storage/       Place scanner, byte + content deduplication, folder sunburst tree, 3-scenario savings & ROI
├── cleanup/       Importance scoring, governance rules & preview, marks, owner notices, leaver handover,
│                  safe carry-out, HTML pointers, restorable data/bin/
├── search/        Passage builder, transactional outbox, vector indexer, RRF hybrid search, grounded ask,
│                  28-question 6-category benchmark, and clean AI corpus export (JSONL / JSON / Markdown)
├── web/           FastAPI server, OpenAPI generator, settings/cleanup/storage/search routes, built React UI
└── cli.py         Unified `ffdrive` CLI (`app`, `scan`, `savings`, `add`, `process`, `search`, `ask`,
                   `export`, `benchmark`, `cleanup`, `place-access`, `index`, `reindex`)
```

---

## Requirement Coverage Summary

| Area | Status | Highlights |
|---|---|---|
| **Storage Inventory & Deduplication** (`UC1`, `UC2`) | Built | Byte-exact + content-identical PDF matching; unopened/unreadable/empty callouts; sunburst space map |
| **Multimodal Recording & Doc Compaction** (`UC3`–`UC5`) | Built | Levels A, B, and C; webcam-ignoring slide crop; number-aware slide matching; lossless PDF slimming |
| **Governance Rules & Owner Locks** (`UC6`) | Built | Editable rules in **Settings**, live impact preview (`6.1`), owner **Important** lock (`6.2`), signed-PDF guard |
| **Safe Clean-up, Leavers & Notices** (`UC8`) | Built | Approval workflow, immediate or scheduled carry-out, owner notices (`8.10`), leaver handover (`8.4`), restorable bin |
| **Honest Savings & Compute ROI** (`UC9`, `N5.1`) | Built | 3-scenario comparison, bin vs purged accounting, `ffdrive` own-data overhead, compute vs annual storage EUR |
| **Hybrid Search & Grounded Q&A** (`UC10`, `N2.2`, `N4.2`) | Built | Code + BM25 + text/image vector RRF, revision superseding, ACL enforcement, `<10s` warm Q&A, live persona switcher |
| **Clean AI & Analytics Export** (`UC12`) | Built | Deduplicated `JSONL` / `JSON` / `Markdown` export via UI & `ffdrive export` with provenance & ACL filtering |
| **Cross-File Entity Knowledge Graph** (`UC11`) | Stage 4 | Deferred beyond MVP; related-slide & version links (`Related` tab) cover document/talk navigation today |

---

## Verification Commands

```bash
docker compose up -d --wait postgres opensearch
npm --prefix ui test -- --run          # 15 UI test suites (130 tests)
npm --prefix ui run build              # OpenAPI types + tsc + Vite bundle + source hash
uv run pytest -m "not slow"            # Fast backend, CLI, search, cleanup & contract suite
```
