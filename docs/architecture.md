# ffdrive — System Architecture & Design

`ffdrive` is a **100% local-first** storage optimization, multimodal compaction, hybrid search, and governed clean-up system. Every component—database, search engine, speech recognition, computer vision, multimodal embeddings, and grounded Q&A models—runs on `127.0.0.1` with zero external cloud calls.

---

## 1. Layered System Architecture

`ffdrive` follows a strict **Ports & Adapters (Hexagonal)** design paired with an authoritative **PostgreSQL Catalogue** and a **Transactional Outbox** feeding **OpenSearch**.

![ffdrive System Architecture](diagrams/system-architecture.png)

*Figure 1 — Layered architecture across entrypoints, domain packages, the 8 swappable engine families, and local stores (`docs/diagrams/system-architecture.puml`).*

### 1.1 Repository & Package Map

```text
ffdrive/
├── ffdrive.toml               # Active engine selection and per-engine options
├── compose.yaml               # Local PostgreSQL 18 (:5433) and OpenSearch 3.9 (:9200)
├── src/ffdrive/
│   ├── cli.py                 # 20-command CLI entrypoint (zero heavy CV/ML imports at startup)
│   ├── core/                  # Catalogue (PostgreSQL + 20 migrations), models, file kinds,
│   │                          # media probe, Outlook .msg parser, numeric/word guards, settings
│   ├── storage/               # Place scanner, SHA-256 & normalized PDF content dedup,
│   │                          # near-duplicate decks, file relations & 2-hop map, timed/fullness
│   │                          # automatic scans, sunburst space tree, 3-scenario savings & ROI
│   ├── processing/            # 5-step checkpointed recording pipeline, 5-pass geometric slide
│   │                          # matcher, 4-gate re-encoded video sub-clip detector, PDF/PPTX/
│   │                          # Office/ebook/image ingest, lossless PDF slimming, version diffs
│   ├── search/                # Passage piece builder, transactional outbox worker, 4-signal RRF
│   │                          # hybrid search, 2-model grounded Ask, 28-question benchmark,
│   │                          # permission-filtered AI export (.zip bundle, JSONL, JSON, Markdown)
│   ├── cleanup/               # File importance (edit age + Viewer opens + CSV access logs),
│   │                          # rule impact preview, proposals & snooze, owner notices,
│   │                          # departing-employee handover split, data/bin/ & .ffdrive.html pointers
│   ├── engines/               # 8 swappable Protocol-typed engine families (see Section 2)
│   └── web/                   # FastAPI server, role-based sessions, job queue, OpenAPI schema,
│                              # and committed React SPA bundle (ui_build/)
├── ui/                        # React + TypeScript + Vite + Tailwind frontend (19 Vitest suites)
└── tests/                     # 1,158 pytest tests mirroring src/, engine contract suites,
                               # self-synthesized ground-truth media fixtures, AST boundary checks
```

### 1.2 Compile-Time Architectural Invariants (`tests/test_structure.py`)

`tests/test_structure.py` parses the Python AST of every file in `src/ffdrive/` on every test run and fails the build if any boundary is violated:

1. **`core/` is self-contained:** `ffdrive.core.*` imports nothing outside `ffdrive.core`.
2. **Engines are pure signal/model adapters:** An engine under `ffdrive.engines.<family>.<name>` may import only `ffdrive.core` (excluding `catalogue.py` and `db.py`), `interface.py` contracts, and its own package—and may write temporary files only inside the `work` folder passed to it.
3. **Callers depend only on engine Protocols:** Domain modules (`storage/`, `processing/`, `search/`, `cleanup/`, `web/`) import only `ffdrive.engines` (the loader) and `ffdrive.engines.<family>.interface`, never an engine's concrete folder.
4. **Leaf entrypoints & fast startup:** Nothing imports `web/` or `cli.py` (except `cli.py` launching the web server), and importing `ffdrive.cli` loads zero heavy native libraries (`cv2`, `torch`, `pymupdf`, `faster_whisper`, `sentence_transformers`).

---

## 2. Swappable Engine Architecture (`ffdrive.toml`)

Every compute-intensive or model-backed capability sits behind a `typing.Protocol` contract in `src/ffdrive/engines/<family>/interface.py` and is verified by a shared contract test suite (`tests/engines/<family>/test_<family>_contract.py`).

| Engine Family | Protocol Contract | Built-in Engine(s) | Shared Domain Responsibility (Outside Engines) |
| :--- | :--- | :--- | :--- |
| **`speech`** | `SpeechEngine.transcribe()` | `faster_whisper` (isolated subprocess; `large-v3-turbo` / `tiny.en`) | Embedded subtitle & sidecar `.vtt`/`.srt` priority, `16 kHz` WAV extraction |
| **`video`** | `VideoEngine.capture()` | **`mint`** (fast still-frame baseline, default)<br>**`ginger`** (multi-layout CV + cross-modal `attention`)<br>**`pepper`** (speech + CV + LLM chapter & shot filter)<br>**`saffron`** (agentic curator w/ local VLM arbiter) | 5-pass companion-deck matching, speaker thumbnails, span linking, `.ffdrive` packaging *(legacy names `stretches`, `sections`, `shotdecider`, `agentic` remain supported)* |
| **`ocr`** | `OcrEngine.read()`, `read_closely()` | `tesseract` | Lexical comparison, `numbers_conflict` guard, `unread_share` diagram flag |
| **`converter`** | `OfficeConverter.to_pdf()` | `libreoffice` (headless, network-stripped links) | Page extraction, speaker notes, text-rendered slide fallback |
| **`embeddings`** | `Embedder.embed_texts/images/query()` | `embeddinggemma` (`768`-d multimodal), `hashing` (fast test double) | Passage chunking, outbox indexing, slide visual vectors |
| **`answers`** | `AnswerModels.decision`, `.writer` | `ollama` (`nimble:9b-q4_K_M` gate + `gemma4:e4b-it-qat` writer) | Evidence selection, `[1, 2, 3]` citation numbering, refusal handling |
| **`search_index`** | `SearchIndex.ensure/write/query()` | `opensearch` (`3.9.0`, 4-way RRF pipeline) | Outbox draining, live PostgreSQL ACL verification, revision superseding |
| **`shrink`** | `Shrinker.can_shrink()`, `smaller()` | `standard` (`ffmpeg` Level C video, `qpdf`/PyMuPDF PDF, WebP image) | Proposal eligibility, page-by-page verification, `data/bin/` retention |

Administrators can switch the active video engine and tune its parameters live under **Settings → Video slide capture** (which persists cleanly to `ffdrive.toml` while preserving comments and advanced keys).

---

## 3. Data Model, Catalogue & Storage Accounting

### 3.1 PostgreSQL 18 Catalogue & Transactional Outbox

PostgreSQL (`127.0.0.1:5433`, 20 SQL migrations under `src/ffdrive/core/migrations/`) is the single source of truth:

- **Places & Access Control (`places`):** Tracks scanned roots (`shared_site`, `personal_drive`, `archive`, `folder`), storage capacity/automatic scan schedules (`018_automatic_scans.sql`), and `allowed_principals` ACLs (`*` for everyone or named groups/users).
- **Content-Addressed Sources & Properties (`sources`, `scanned_files`):** Deduplicates identical files by `SHA-256` and normalized page-content fingerprints (`008_content_fingerprint.sql`), extracts rich file metadata across PDFs, Office files, media containers, images, and `.msg` emails while **stripping GPS coordinates** for privacy, and parses Ericsson document numbers (`6/221 09-ABC 100 0001`) and revisions (`Rev A` → `Rev B`).
- **Slides, Spans & Linked Sentences (`slides`, `slide_spans`, `sentences`):** Stores each unique slide once across the entire organization; recordings reference slides via `[start_s, end_s]` spans and time-linked spoken sentences.
- **Typed File Relations (`file_relations`, `019_file_relations.sql`):** Materializes `same_content`, `version_of`, `shares_slides`, `mentions`, and `part_of` (verified video sub-clips) links, powering both the **Viewer → Related** tab and the 2-hop interactive **Search → Map**.
- **Transactional Outbox (`piece_outbox`):** Every passage addition, deletion, or place-ACL update writes an outbox event inside the same PostgreSQL transaction. OpenSearch (`127.0.0.1:9200`) is a pure, rebuildable search projection (`ffdrive reindex`).

### 3.2 Honest Savings Accounting (`storage/savings.py`)

`ffdrive` never inflates storage savings:

1. **Net of `ffdrive` overhead:** `after_bytes` always includes `data/out/*.ffdrive` packages, stored `.webp` slides, and thumbnails. If `ffdrive`'s own artifacts exceed freed bytes on a tiny folder, the UI reports *"No space saved yet."*
2. **Freed vs. Open Proposals vs. Bin:** **Storage → Savings** separates bytes *truly freed* by carried-out clean-up from what *open proposals could free*, and separates restorable originals waiting in `data/bin/` from bytes permanently purged.
3. **Three Clean-up Scenarios & Compute ROI:** Compares *Duplicates only*, *Balanced clean-up* (`Level B`), and *Maximum shrinkage* (`Level A`), alongside measured processing wall-time and estimated EUR compute cost vs. annual enterprise storage saved.

---

## 4. Hybrid Search, Grounded Ask & Governed Clean-up Flows

![Hybrid Search, Ask & Governed Clean-up Lifecycles](diagrams/search-ask-cleanup.png)

*Figure 2 — End-to-end execution paths for (A) 4-signal Hybrid Search, Multi-Turn Ask & Clean AI Export and (B) Human-in-the-Loop Safe Clean-up (`docs/diagrams/search-ask-cleanup.puml`).*

### 4.1 Four-Signal Hybrid Search, Multi-Turn `Ask` & Clean AI Export

1. **Four-Signal Reciprocal Rank Fusion (RRF):** Every query combines (a) exact technical code matching (`4490`, `X10`, `115W`), (b) BM25 lexical relevance, (c) `EmbeddingGemma 2` `768`-d text semantic similarity, and (d) `EmbeddingGemma 2` `768`-d slide-image visual similarity.
2. **Dual-Layer Permission Enforcement & Revision Superseding:** OpenSearch pre-filters by `allowed_principals`, and the backend re-verifies every candidate against PostgreSQL before returning any passage, answer, relation edge, or export row. In global searches, newer document revisions (`Rev C`) automatically supersede older revisions (`Rev B`); when filtering to a specific place, older copies in that place remain visible and are explicitly badged as older.
3. **Two-Stage Grounded `Ask` (`#/ask`):**
   - **Stage 1 — Sufficiency Gate (`nimble:9b-q4_K_M`):** Evaluates whether retrieved passages actually contain the answer (and triggers a targeted follow-up retrieval when needed). If evidence is missing, `ffdrive` immediately replies *"Nothing in the files you can open answers this"*—eliminating hallucinations.
   - **Stage 2 — Cited Writer (`gemma4:e4b-it-qat`):** Synthesizes a concise answer with numbered citations (`[1]`, `[2]`, `[3]`) ordered strictly as cited, supporting multi-turn follow-up questions in **Ask**.
4. **Clean Data for AI (`search/export.py`):** Exports permission-checked, revision-current, slide-deduplicated corpora as a self-contained **`.zip` bundle** (passages + unique `.webp` slides + embedded figures + `.opus` speech tracks + `.vtt` subtitles + complete file/copy/version/provenance records) or lightweight **JSONL**, **JSON**, or **Markdown**.

### 4.2 Safety & Governance Invariants

- **Never deletes the sole copy (`N1.1`):** Verified at proposal time, API approval, and immediately prior to disk removal by re-hashing `SHA-256` on disk.
- **4-Gate Re-Encoded Sub-Clip Verification (`processing/subclips.py`):** Combines `8 kHz` STFT audio constellations with `0.5 fps` visual `pHash` alignment to locate shorter re-encoded clips inside master recordings, proposing clean-up only when (1) temporally contained, (2) resolution/audio parity holds, (3) parent slide/transcript coverage is verified, and (4) replaced by a `#t=<offset>` `.ffdrive.html` pointer + `data/bin/` backup.
- **Usage-Aware Importance (`storage/importance.py`):** Combines file age, shared-vs-personal place type, cross-file references, Viewer opens, and imported storage CSV audit logs (`ffdrive access-log`), plus explicit owner **Important** locks.
- **Human Approval, Snooze, Owner Notices & Leaver Split:** Proposals can be approved (7-day copy / 30-day downgrade cooling-off, or `--now`), declined, or snoozed (*"Ask again in a week / month / 3 months / year"*). Content owners receive **Owner notices** with 1-click **Keep original**. Departing employees' drives split cleanly into removable shared duplicates vs. protected unique handover files.

---

## 5. Redrawing Architecture Diagrams

```bash
plantuml -tpng docs/diagrams/how-it-works-plain.puml docs/diagrams/system-architecture.puml docs/diagrams/search-ask-cleanup.puml
```
