# ffdrive

**Free up storage without losing knowledge—and turn recordings and documents into searchable, permission-safe, AI-ready data.**

`ffdrive` compacts multi-gigabyte meeting recordings into lightweight packages of linked transcripts, slides, and optional speech (`~98%` smaller), finds exact, content-identical, revised, and sub-clip duplicates across storage places, and keeps every slide and spoken sentence searchable after originals are cleaned up. Everything runs **100% locally on `127.0.0.1`** with open-source tools and local models—no cloud APIs and no sensitive data ever leaves the machine.

Built as a general-purpose enterprise storage optimization and knowledge activation platform, first demonstrated on Ericsson's *Data Storage Optimization* challenge at the Campor × BUILD Hackathon (13–15 November 2026).

---

## How `ffdrive` Works (In Plain Words)

![How ffdrive works in plain words](docs/diagrams/how-it-works-plain.png)

1. **Looks inside your folders without changing anything** — finds identical copies across team sites and personal drives, links older and newer versions of the same presentation, and spots shorter highlight clips cut from longer recordings.
2. **Keeps the knowledge, drops the wasted pixels** — turns a `~1 GB` slide-driven meeting recording into the unique slides shown (linked directly to the original presentation), every spoken sentence, and optional compact voice (`~98%` smaller).
3. **Puts people in charge of every byte freed** — warns file owners before anything changes, separates a departing colleague's shared copies from unique handover files, leaves a clickable pointer where a duplicate was removed, and holds originals in a Bin for one-click undo.

<details>
<summary><strong>Technical Data Flow & System Architecture (click to expand or see <a href="docs/architecture.md">docs/architecture.md</a>)</strong></summary>

```mermaid
flowchart LR
    subgraph In["1. Storage Places & Files"]
        P["Shared Sites · Personal Drives · Archives<br/>Recordings, PDFs, PPTX, Office, .msg Chats, Images"]
    end

    subgraph Core["2. Local Catalogue & Processing (127.0.0.1)"]
        S["Place Scanner & Dedup<br/>SHA-256 · PDF Content · 4-Gate Sub-Clips"]
        C["Multimodal Compaction<br/>Whisper + 4 Video Engines + 5-Pass Slide Match"]
        DB[("PostgreSQL 18 Catalogue<br/>Slides · Spans · Revisions · Relations · ACLs")]
        OS[("OpenSearch 3.9<br/>Codes + BM25 + EmbeddingGemma 2")]
    end

    subgraph Out["3. Safe Clean-up & Data Activation"]
        CL["Human-Approved Clean-up<br/>Proposals · Leaver Split · Notices · Bin Restore"]
        VW["Interactive Viewer & Watch Mode<br/>Synced Opus Speech + Crisp Deck Slides"]
        QA["Hybrid Search, Ask & 2-Hop Map<br/>Cited [1, 2, 3] Answers · Zero Hallucination"]
        AI["Clean Data for AI<br/>ACL-Safe .zip Bundle · JSONL · Markdown"]
    end

    P --> S --> DB
    P --> C --> DB
    DB -->|Transactional Outbox| OS
    DB --> CL
    DB --> VW
    OS & DB --> QA
    DB --> AI
```

![ffdrive System Architecture](docs/diagrams/system-architecture.png)

</details>

---

## Key Capabilities

### 1. Multimodal Recording & Document Compaction
- **Three recording shrinkage levels:**
  - **Level A (`~1–2 MB` for a 2-hour talk):** Timestamped transcript (`transcript.vtt`, `content.md`), chapter markers (`chapters.vtt`), speaker thumbnails, and deduplicated slides.
  - **Level B (`~9 MB/hour` added, `~98%` smaller than video):** Level A plus `16 kHz` VoIP Opus speech (`audio.opus`) for synchronized **Watch mode** playback.
  - **Level C:** Re-encoded `360p` video for continuous-motion recordings (live coding, UI demos) automatically flagged by `ffdrive`'s **Motion warning**.
- **Authoritative companion-deck slide matching:** A 5-pass matcher (`dHash` → ORB/RootSIFT + `USAC_MAGSAC` homography + numeric-conflict guard) turns noisy Microsoft Teams-framed or red-inked video stretches into **zero-byte pointers to crisp vector pages in companion PDFs/PPTXs**—while refusing to merge slides if any KPI number changed (`120W` vs `115W`).
- **Four swappable video engines** selectable live in **Settings → Video slide capture** (or `ffdrive.toml`):
  - **Mint** *(default)* — fast, lightweight still-frame slide & webcam baseline.
  - **Ginger** — multi-layout CV (`3x3` Birchfield-Tomasi cells, FFT clock/caption masking, 3-state Viterbi, YuNet mouth motion) + optional **cross-modal speech-to-screen attention**.
  - **Pepper** — speech cues + CV shots + local Ollama LLM chapter planner & shot filter.
  - **Saffron** — autonomous agentic curator calling a local Ollama vision-language model on ambiguous moments and dense diagrams.
- **Documents, revisions & chats:** Lossless page-verified PDF slimming (`qpdf`/PyMuPDF), PowerPoint slide + speaker-note + hidden-slide ingestion, Ericsson document-number (`6/221 09-ABC 100 0001`) and revision (`Rev A` → `Rev B`) linking with side-by-side visual diffing, native offline Outlook `.msg` meeting chat alignment, and privacy-safe metadata extraction (GPS coordinates stripped).

```mermaid
flowchart LR
    V["Input Recording<br/>(.mp4, .mkv, .mov, audio)"] --> S1["1. Stream Probe<br/>& SHA-256 Resume"]
    S1 --> S2["2. Speech to Text<br/>Subtitles / .vtt / faster-whisper"]
    S2 --> S3["3. VideoEngine Capture<br/>Mint · Ginger (+Attention) · Pepper · Saffron"]
    S3 --> M["5-Pass Slide Matcher<br/>Deck Homography & Number Guard"]
    M --> S4["4. Overlap Linking<br/>& Outbox Search Pieces"]
    S4 --> S5["5. <name>.ffdrive Package<br/>Level A (Text+Slides) / Level B (+Opus)"]
```

### 2. Storage Visibility, Sub-Clip Detection & Honest Savings
- **Multi-layer duplicate & relation discovery:** Catches byte-exact copies (`SHA-256`), content-identical re-saved PDFs, shared slides across presentations, revised decks, cross-file mentions, and **4-gate Shazam-style re-encoded video sub-clips** (matching `8 kHz` audio constellations + `0.5 fps` `pHash` sequences inside longer master recordings).
- **Honest accounting:** **Storage → Savings** separates bytes *truly freed* from what *open proposals could free*, subtracts `ffdrive`'s own `.ffdrive` package footprint, separates restorable files waiting in `data/bin/` from permanently purged space, compares **three clean-up scenarios** (*Duplicates only*, *Balanced clean-up*, *Maximum shrinkage*), and weighs one-time processing compute against annual storage saved.

### 3. Governed, Reversible Clean-up

```mermaid
flowchart TD
    SC["Manual or Timed / Fullness Auto-Scan"] --> IMP["Usage-Aware Importance<br/>Edit Age + Viewer Opens + CSV Access Logs + Important Locks"]
    IMP --> PR["Proposals · Owner Notices · Departing Person Split"]
    PR -->|Decline / Snooze| SN["Closed or Ask Again in 1w / 1m / 3m / 1y"]
    PR -->|Admin Approves| G["Pre-Execution Guards<br/>Never Delete Sole Copy · Never Touch Signed/Locked PDFs"]
    G --> BIN["Move Original to data/bin/ (30–90d)<br/>& Leave Clickable .ffdrive.html Pointer"]
    BIN -->|1-Click Undo| RES["Restored to Exact Original Path"]
```

- **Nothing is ever deleted automatically.** Timed and fullness-triggered **Automatic scans** only propose.
- **Content-owner protection:** Dry-run **Preview impact** before saving rules (with *"Last changed by"* attribution), owner **Important** locks, pre-replacement **Owner notices** with 1-click **Keep original**, and a dedicated **Departing person's files** workflow that proposes removing only verified shared copies while keeping unique files untouched for handover.

### 4. Permission-Safe Hybrid Search, Multi-Turn `Ask`, `Map` & Clean AI Export
- **4-signal Hybrid Search (`#/search`):** Fuses exact technical codes (`4490`, `X10`), BM25 keywords, `EmbeddingGemma 2` text embeddings, and slide-image visual embeddings via Reciprocal Rank Fusion (RRF), preferring newer document revisions automatically.
- **2-hop Relation `Map` (`#/search`):** Interactive graph showing how files connect via `same_content`, `version_of`, `shares_slides`, `mentions`, and `part_of`.
- **Grounded Multi-Turn `Ask` (`#/ask`):** Uses two local Ollama models—`nimble:9b-q4_K_M` checks whether retrieved passages genuinely answer the question, and `gemma4:e4b-it-qat` writes a cited answer (`[1]`, `[2]`, `[3]`) or cleanly refuses (*"Nothing in the files you can open answers this"*).
- **Dual-layer ACLs & Roles:** Sign-in accounts (`admin` vs `user`) and per-place access lists (`allowed_principals`) enforced in OpenSearch *and* re-verified in PostgreSQL across Library, Viewer, Search, Map, Ask, and Exports.
- **Clean Data for AI:** One-click `.zip` bundle (passages + unique `.webp` slides + figures + `.opus` speech + `.vtt` transcripts + full file/version/provenance records) or lightweight **JSONL**, **JSON**, or **Markdown**.

---

## Application Views

| View | Access | What You Can Do |
| :--- | :--- | :--- |
| **Library** (`#/library`) | User & Admin | Add files/folders via path browser or upload (Admin), filter by name/type/place, sort by any column, follow processing, and open items |
| **Viewer** (`#/item/<id>`) | User & Admin | Read slide-linked transcripts, play **Watch mode** (`Level B`), inspect **Related** & **Check** logs, **Compare versions** side-by-side |
| **Search** (`#/search`) | User & Admin | Run 4-signal hybrid search, explore the 2-hop file **Map**, and download **Clean data for AI** (`.zip`, `JSONL`, `Markdown`) |
| **Ask** (`#/ask`) | User & Admin | Multi-turn conversational Q&A grounded strictly in permitted files with numbered `[1, 2, 3]` citations |
| **Storage** (`#/storage`) | Admin | Scan/forget places, explore the interactive sunburst **Space map**, inspect **Duplicates**, and view 3-scenario **Savings** & ROI |
| **Clean-up** (`#/cleanup`) | Admin | Approve, decline, or snooze **Proposals**, manage **Owner notices**, run **Departing person's files**, and **Restore** from **Bin** |
| **Users** (`#/users`) | Admin | Create accounts, assign `admin` or `user` roles, and reset passwords |
| **Settings** (`#/settings`) | Admin | Edit clean-up rules with **Preview impact**, manage **Important** locks & **Place access**, import **Access logs**, configure **Automatic scans**, and pick the **Video slide capture** engine |

---

## Supported Formats & `.ffdrive` Package Layout

| Kind | Extensions | How `ffdrive` Processes Them |
| :--- | :--- | :--- |
| **Recordings** | `.mp4`, `.mov`, `.m4v`, `.mkv`, `.webm`, `.avi`, `.wmv`, `.m4a`, `.mp3`, `.wav`, `.aac`, `.ogg`, `.flac` | Speech-to-text, slide capture & companion-deck matching, sentence-to-slide linking, optional Opus speech (`Level B`) |
| **PDFs** | `.pdf` | One slide per page with native text; lossless page-checked smaller copy when smaller (signed/locked PDFs untouched) |
| **PowerPoint Decks** | `.pptx` | One slide per slide (including hidden slides), speaker notes, Ericsson doc-number & revision linking |
| **Documents & Chats** | `.docx`, `.xlsx`, `.odt`, `.odp`, `.txt`, `.md`, `.html`, `.htm`, `.xhtml`, `.svg`, `.epub`, `.xps`, `.fb2`, `.mobi`, `.cbz`, `.msg` | Page-by-page text & embedded figures (network-isolated LibreOffice conversion for Office files; offline MAPI parser + recording timestamp alignment for `.msg` chats) |
| **Pictures** | `.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.tif`, `.tiff`, `.webp` | Single slide with Tesseract OCR & visual embedding |

Every processed item writes a self-contained, browser-readable package under `data/out/<name>.ffdrive/` containing `manifest.json`, `content.md`, `slides/`, `thumbnails/`, `figures/`, plus `transcript.vtt`, `chapters.vtt`, and optional `audio.opus` for recordings.

---

## Installation & Quickstart

### 1. System Prerequisites

`ffdrive` runs on **macOS** and **Linux** (Windows via PowerShell/winget is also supported; see note below). You need:
- **[uv](https://docs.astral.sh/uv/)** (installs Python 3.12 and dependencies),
- **Docker** (runs PostgreSQL 18 on `127.0.0.1:5433` and OpenSearch 3.9 on `127.0.0.1:9200`),
- **FFmpeg** and **Tesseract OCR**,
- **LibreOffice** (recommended, for Office files & PPTX rendering) and **qpdf** (optional, for fast lossless PDF slimming),
- **[Ollama](https://ollama.com)** (optional, for grounded **Ask** answers and the `pepper`/`saffron` video engines).

#### macOS
```bash
brew install uv ffmpeg tesseract qpdf ollama
brew install --cask docker libreoffice
```

#### Linux (Debian / Ubuntu)
```bash
sudo apt update && sudo apt install ffmpeg tesseract-ocr libreoffice-writer libreoffice-calc libreoffice-impress qpdf
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -fsSL https://ollama.com/install.sh | sh
```
*(If OpenSearch exits at startup on Linux mentioning `vm.max_map_count`, run `sudo sysctl -w vm.max_map_count=262144`.)*

#### Windows (PowerShell)
```powershell
winget install --id astral-sh.uv -e
winget install --id Gyan.FFmpeg -e
winget install --id UB-Mannheim.TesseractOCR -e
winget install --id Docker.DockerDesktop -e
winget install --id TheDocumentFoundation.LibreOffice -e
winget install --id QPDF.QPDF -e
winget install --id Ollama.Ollama -e
```

### 2. Pull Local Answer Models (Optional but Recommended)

```bash
OLLAMA_MAX_LOADED_MODELS=2 ollama serve &
ollama pull nimble:9b-q4_K_M      # Evidence sufficiency gate
ollama pull gemma4:e4b-it-qat     # Grounded answer writer (and Saffron VLM)
```
*(Without Ollama, hybrid search and everything else still work—questions return matching passages without a synthesized answer.)*

### 3. Start `ffdrive`

```bash
docker compose up -d --wait postgres opensearch
uv sync
uv run ffdrive add-user admin --admin   # First time only: create your admin account
uv run ffdrive app                      # Opens http://127.0.0.1:8000
```

Useful launch flags:
- `--port 8010` — run on another port if `8000` is in use.
- `--model tiny.en` — use the lightweight Whisper model for quick testing (default `large-v3-turbo`, ~`1.6 GB` downloaded once).
- `--demo-personas "Everyone:*;Engineer:eng;HR Lead:hr"` — display a live **Viewing as** ACL persona switcher in the top bar for demonstrations.

> **Security note for local demos:** OpenSearch listens on `127.0.0.1:9200` with its security plugin disabled for zero-config single-laptop setup. Before deploying on a shared multi-user server, enable OpenSearch's security plugin and TLS.

---

## Command-Line Reference (`uv run ffdrive ...`)

| Category | Command | Description |
| :--- | :--- | :--- |
| **Web App & Accounts** | `ffdrive app [--port 8000] [--model NAME]` | Launch the FastAPI + React web app on `127.0.0.1` |
| | `ffdrive add-user NAME [--admin]` | Create a user or admin account |
| | `ffdrive set-password NAME` | Reset an account password and revoke active sessions |
| **Ingest & Compact** | `ffdrive add <file...>` | Ingest PDFs, PPTX decks, documents, `.msg` chats, or pictures |
| | `ffdrive process [--level A\|B] <recording>` | Compact a recording into a `.ffdrive` package |
| **Storage & Savings** | `ffdrive scan <folder> [--name ...] [--kind ...]` | Scan a folder into the Catalogue without modifying files |
| | `ffdrive forget <place>` | Forget a scanned place and close its open clean-up proposals |
| | `ffdrive duplicates` | List duplicate groups across scanned places and which copy stays |
| | `ffdrive savings [--scenarios]` | Show freed vs. proposed savings, 3 scenarios, bin space & compute ROI |
| | `ffdrive place-access <place> <principal...>` | Set who may open a place (`*` = everyone) |
| | `ffdrive access-log <audit.csv>` | Import storage access timestamps (`path,time`) into importance scoring |
| **Search, Ask & AI** | `ffdrive search "<query>" [--principal ...]` | Run 4-signal hybrid search from the terminal |
| | `ffdrive ask "<question>" [--principal ...]` | Ask a grounded question and print cited sources |
| | `ffdrive export --format bundle\|jsonl\|json\|markdown -o <path>` | Export ACL-filtered, deduplicated AI data (`.zip` bundle or text) |
| | `ffdrive index` / `ffdrive reindex` | Backfill embeddings (`index`) or rebuild OpenSearch from Postgres (`reindex`) |
| | `ffdrive benchmark [questions.jsonl]` | Run the 28-question, 6-category retrieval & grounding benchmark |
| **Governed Clean-up** | `ffdrive cleanup propose` / `list` | Propose or list clean-up marks across scanned places |
| | `ffdrive cleanup approve [--now] <id...>` | Approve proposals (7d/30d cooling-off, or due immediately with `--now`) |
| | `ffdrive cleanup decline <id...>` / `cancel <id...>` | Decline proposed marks or cancel approved marks |
| | `ffdrive cleanup notices` / `keep <id>` | View owner pre-replacement notices or opt out (`Keep original`) |
| | `ffdrive cleanup important <path>` | Lock a file as important so clean-up never touches it |
| | `ffdrive cleanup leaver --owner <name> [--propose]` | Separate a departing employee's safe duplicates from unique handover files |
| | `ffdrive cleanup run` | Execute due approved marks and purge expired `data/bin/` items |
| | `ffdrive cleanup bin` / `restore <id...>` | Inspect `data/bin/` or restore removed files in one step |

Engine selection and per-engine tuning live in [`ffdrive.toml`](ffdrive.toml).

---

## Documentation

- **[System Architecture & Design (`docs/architecture.md`)](docs/architecture.md)** — Layered package architecture, AST boundary invariants, the 8 swappable engine families, PostgreSQL Catalogue & Outbox design, 4-signal Hybrid Search / Ask / AI Export, and clean-up safety guarantees.
- **[Recording Compaction & Slide-Matching Pipeline (`docs/recording-pipeline.md`)](docs/recording-pipeline.md)** — Step-by-step specification of the 5-step recording runner, the 4 selectable video engines (`mint`, `ginger` + cross-modal attention, `pepper`, `saffron`), `ginger`'s internal CV stages, and the 5-pass companion-deck homography matcher.

---

## Development & Testing

The automated test suite comprises **`1,158` Python (`pytest`) tests** and **`198` React/TypeScript (`vitest`) tests** (`1,356` tests total), synthesizing its own ground-truth recordings, PDFs, and decks (`tests/samples.py`).

```bash
docker compose up -d --wait postgres opensearch
uv run pytest -m "not slow"           # Fast backend, CLI, engine contract & AST structure tests
uv run pytest                         # Full Python suite including Whisper ASR integration tests
npm --prefix ui test -- --run         # 19 React/TypeScript UI test suites (198 tests)
```

### Modifying the Frontend (`ui/`)

The pre-built React SPA is committed in `src/ffdrive/web/ui_build/` so running `ffdrive app` does not require Node.js. When editing `ui/` (Node 20.19+):

```bash
npm --prefix ui ci
npm --prefix ui run dev               # Dev server on http://127.0.0.1:5173 proxying API to :8000
npm --prefix ui run build             # Rebuild before committing (enforced by tests/web/test_ui_build.py)
```

If you change FastAPI response schemas, regenerate the OpenAPI spec and TypeScript types first:

```bash
uv run python -m ffdrive.web.openapi > ui/openapi.json
npm --prefix ui run types
npm --prefix ui run build
```
