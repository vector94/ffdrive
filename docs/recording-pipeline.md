# ffdrive — Recording Compaction & Slide-Matching Pipeline

*As-Built Technical Specification (`src/ffdrive/processing/` & `src/ffdrive/engines/video/`)*

---

## Executive Summary

`ffdrive` compacts long enterprise recordings—slide presentations, Microsoft Teams and Zoom meetings, town-hall broadcasts, whiteboard sessions, and software talks—into portable, self-contained `.ffdrive` packages (`98%–99.7%` smaller than raw video) while keeping every spoken sentence, every unique slide, exact numeric KPIs, and companion-deck links searchable offline.

This document specifies:
1. The **5-step checkpointed `process_recording()` pipeline** (`src/ffdrive/processing/recordings.py`),
2. All **four selectable `VideoEngine` implementations** (`mint`, `ginger`, `pepper`, `saffron`) configurable in **Settings → Video slide capture** or `ffdrive.toml`,
3. The internal stages of **`mint`**, **`ginger`** (including its 3-part cross-modal `attention.py`), **`pepper`**, and **`saffron`**, and
4. The shared **5-pass companion-deck & geometric slide matcher** (`src/ffdrive/processing/match.py`).

---

## 1. End-to-End Recording Pipeline Overview

`process_recording()` in `src/ffdrive/processing/recordings.py` orchestrates five sequential, checkpointed phases (`STEPS = ("speech", "slides", "package")`) persisted in PostgreSQL (`Catalogue`). If a run is interrupted midway, re-running resumes from the exact unfinished step under the same `run_id`.

![End-to-end recording pipeline](diagrams/recording-pipeline-overview.png)

*Figure 1 — End-to-end 5-step recording compaction flow (`docs/diagrams/recording-pipeline-overview.puml`).*

### 1.1 Five-Step Dataflow Summary

| Step | Primary Module(s) | Inputs | Outputs | Checkpoint |
| :--- | :--- | :--- | :--- | :--- |
| **1. Check & Validate** | `core/probe.py`, `processing/recordings.py` | Raw media path (`.mp4`, `.mov`, `.m4v`, `.mkv`, `.webm`, `.avi`, `.wmv`, `.mp3`, `.m4a`, `.wav`, `.flac`, etc.) | Validated `MediaInfo`, content-addressed `recording_id` (`SHA-256`), `work/<id>/` dir, active `run_id` | `sources` & `steps` |
| **2. Speech to Text** | `processing/transcripts.py`, `engines/speech/` | Embedded subtitle stream, sidecar `.vtt`/`.srt`, or extracted `16 kHz` mono PCM WAV | Timestamped `list[Sentence]` in `work/<id>/sentences.json` + transcript audit log | `speech` |
| **3. Video Slide Capture & Matching** | `engines/video/{mint,ginger,pepper,saffron}/`, `processing/match.py` | Video stream + `OcrEngine` + spoken `Sentence` cues + `Catalogue` slides | Deduplicated `SlideSpan` rows (`SLIDE` & `SPEAKER_ONLY`), speaker `.webp` thumbnails, `motion_warning` flag | `slides` |
| **4. Temporal Linking & Search Indexing** | `processing/link.py`, `search/pieces.py` | `sentences.json` + `SlideSpan` rows (+ sibling `.msg` chat timestamps when present) | `LinkedSentence` rows in PostgreSQL + outbox-synced `Piece` docs in OpenSearch | Grouped with `package` |
| **5. Package Generation** | `processing/package.py` | `Catalogue` metadata, spans, linked sentences, slide/thumbnail files, optional Opus audio | `<stem>.ffdrive/` (`manifest.json`, `content.md`, `transcript.vtt`, `chapters.vtt`, `slides/`, `thumbnails/`, optional `audio.opus`) | `package` |

### 1.2 Core Pipeline Guarantees

1. **Content-Addressed Identity (`SHA-256`):** Identical recordings stored in multiple folders reuse the canonical `recording_id` and are never transcribed or OCR'd twice.
2. **Transactional Cleanup on Corrupt Media:** If `probe_media()`, audio extraction, or video decoding raises `UnreadableMediaError`, partial database rows, unreferenced slides, and `work/<id>/` are rolled back cleanly.
3. **Monotonic Package Level Protection:** Package levels are ordered (`A < B < C`). Re-processing a recording already packaged at **Level B** (with `audio.opus` speech) at **Level A** without `--force` preserves the stored speech track.

---

## 2. Four Swappable Video Engines & Layer Architecture

Every video engine implements `VideoEngine.capture()` (`src/ffdrive/engines/video/interface.py`) and passes the shared video contract suite (`tests/engines/video/test_video_contract.py`). Administrators switch engines in **Settings → Video slide capture** or `[engines] video = "..."` in `ffdrive.toml` (legacy names `stretches`, `sections`, `shotdecider`, and `agentic` map automatically via `ENGINE_ALIASES`).

| Engine | Legacy Alias | Approach & Best Fit | Key Configurable Options (`[options.video.<name>]`) |
| :--- | :--- | :--- | :--- |
| **`mint`** *(default)* | `stretches` | Fast, lightweight still-frame slide crop, webcam masking, face check, and progressive bullet build join. Best for clean slide shares and rapid batch runs. | None (zero-configuration baseline). |
| **`ginger`** | `sections` | Deep multi-layout CV (`3x3` BT cells, FFT clock/caption masks, 3-state Viterbi, YuNet mouth motion, broadcast overlay cards) + optional **cross-modal speech-to-screen attention**. | `timeline_fps`, `timeline_width`, `min_stretch_s`, `min_subhold_s`, `occlusion_bridge_s`, `merge_builds`, `use_attention` (`true` by default). |
| **`pepper`** | `shotdecider` | Combines speech cues, 15 s motion profiling, local Ollama LLM (`llama3.1:8b`) chapter planning, candidate shot scoring, and subtitle-band-excluded OCR. | `use_llm`, `llm_model`, `url`. |
| **`saffron`** | `agentic` | Coarse-to-fine deterministic CV + speech cues + bounded calls to a local Ollama VLM (`gemma4:e4b-it-qat`) on ambiguous builds, diagrams, and spoken visual cues. | `use_vlm`, `vlm_model`, `url`, `max_vlm_calls`, `read_diagrams`, `rescue_spoken_gaps`, `min_stretch_s`. |

![Recording architecture, 4 video engines and ginger module DAG](diagrams/recording-pipeline-architecture.png)

*Figure 2 — System layer boundaries, the 4 selectable `VideoEngine` implementations, and the 10-module acyclic dependency graph inside `engines/video/ginger/` (`docs/diagrams/recording-pipeline-architecture.puml`).*

---

## 3. Steps 1 & 2 in Detail: Validation, Checkpoints & Speech Extraction

![Steps 1 and 2 in detail](diagrams/recording-pipeline-step1-2-check-speech.png)

*Figure 3 — Media stream verification, SHA-256 checkpoint resolution, and the 3-tier transcript/Whisper cascade (`docs/diagrams/recording-pipeline-step1-2-check-speech.puml`).*

1. **Stream & Packet Probe (`core/probe.py`):** Verifies container duration, audio/video streams, UTF-8 text subtitle tracks, and decodable packets via `ffprobe`/`ffmpeg` while streaming the full-file `SHA-256`.
2. **Three-Tier Transcript Cascade (`processing/transcripts.py`):**
   - **Tier 1 — Embedded Subtitles:** Extracts text subtitle tracks directly into `Sentence` cues.
   - **Tier 2 — Sidecar `.vtt` / `.srt`:** Loads matching sidecar files while preserving `<v Speaker>` voice labels.
   - **Tier 3 — Isolated `faster-whisper` Worker:** Extracts `16 kHz` mono WAV, filters silence/music with **Silero VAD**, decodes unconditioned ~30 s windows (`condition_on_previous_text=False`) to prevent repetition cascades, splits on word-level punctuation timestamps, collapses `3+` repeated hallucinations, flags low-probability segments (`unsure=True`), and deletes `sound.wav` in a `finally` block.

---

## 4. How Each Video Engine Works Internally

### 4.1 `mint` (`engines/video/mint/`) — Fast Still-Frame Baseline
1. **Slide Area (`area.py`):** Samples ~30 points across the video, masks fast-moving webcam/face zones, and isolates the slide rectangle (`framed` border → active content `groups` → `whole picture`).
2. **Unchanging Stretches (`stretches.py`):** Scans the cropped slide area for settled stretches (`>= 3.0 s`), re-checking stretches longer than `120 s` for slow whiteboard additions, and writes motion metrics for `motion_share`.
3. **Streaming Classification & Build Join (`screen.py`, `builds.py`):** Decodes one frame at a time (`BLANK` dropped, `SPEAKER_ONLY` emitted as speaker thumbnail, `SLIDE` read with Tesseract and merged forward when an earlier step's words are a subset of the next stretch without numeric conflict).

### 4.2 `ginger` (`engines/video/ginger/`) — Multi-Layout CV + Cross-Modal Attention

#### Step 3a: `2 fps` Timeline Scan, Nuisance Masks & Viterbi Regimes

![Step 3a timeline scan and Viterbi regimes](diagrams/recording-pipeline-step3a-timeline.png)

*Figure 4 — Rotation-normalized `2 fps` scan, `3x3` BT cell differences, FFT/caption masking, and 3-state Viterbi decoding (`docs/diagrams/recording-pipeline-step3a-timeline.puml`).*

- **Container Normalization (`session.py`):** Applies `90°`/`180°`/`270°` display-matrix rotation, normalizes signed `start_time` offsets, and indexes keyframe PTS timestamps via PyAV.
- **Noise-Robust Change & Nuisance Masks (`timeline.py`):** Streams once at `2.0 fps` (`<= 640 px`); computes **`3x3` Birchfield-Tomasi (`BT`)** cell differences and subtracts codec I-frame quantization pulses; masks `0.08–0.85 Hz` periodic pixels via **`4096`-px temporal FFT** (clocks, cursors, spinners) and masks bottom-band live caption churn; flags uniform blank screens (`p99 - p1 <= 12`) before border cropping.
- **3-State Viterbi & `12 fps` Boundary Refinement:** Decodes `{blank, static, dynamic}` globally and snaps boundaries locally within `+/- 0.6 s` at `12 fps` (`~83 ms` precision).

#### Step 3b: Slide Localization, Static Holds & Dynamic Regimes

![Step 3b slide localization and dynamic regimes](diagrams/recording-pipeline-step3b-capture.png)

*Figure 5 — Structural layout splitting, slide-box localization, multi-click sub-hold recovery, and dynamic regime classification (`docs/diagrams/recording-pipeline-step3b-capture.puml`).*

- **Static Sections (`area.py`, `stretches.py`):** Splits mid-talk layout changes at local maxima of Sobel `step - spread`; localizes the slide rectangle excluding PiP zones; extracts `>= 3.0 s` holds plus `>= 2.0 s` multi-click sub-holds inside `>= 4.5 s` gaps (rejecting `< 2.0 s` Q&A scrubs); picks peak-Laplacian-sharpness frames into disk-backed **`FrameStash`** while masking overlapping PiP regions in the OCR copy.
- **Dynamic Sections (`dynamic.py`):** Separates `slide_with_motion` (`<= 42%` moving embedded video/PiP on a static slide), `camera_people` (OpenCV **YuNet** 5-landmark face + mouth-ROI motion `> 1.8`), transient zero-face slide scrubs (dropped), and continuous `motion_demo` screen shares (`HPP >= 18.0`).

#### Step 3c: Causal Post-OCR Consolidation, Broadcast Cards & Cross-Modal Attention

![Step 3c causal post-OCR consolidation and attention](diagrams/recording-pipeline-step3c-consolidate.png)

*Figure 6 — Causal post-OCR consolidation, broadcast overlay cards, and 3-part cross-modal attention (`docs/diagrams/recording-pipeline-step3c-consolidate.puml`).*

1. **Dual-Polarity OCR & Speaker Re-check (`detectors.py`):** Parallel Tesseract OCR plus inverted-polarity OCR on dark screens (`mean luma < 85`); reclassifies low-word (`< 5`) face-dominated shots to `camera_people`.
2. **Safe Build Consolidation (`builds.py`):** Bridges `<= 6.0 s` speaker/blank occlusions, deduplicates adjacent spans, and folds progressive bullet/ink/chart builds—**unconditionally blocked whenever `numbers_conflict` detects any changed KPI number (`120k` vs `150k`)**.
3. **Broadcast Overlay Cards (`extract_camera_overlay_cards`):** Splits stationary lower-third/KPI banners (`>= 4.0 s`, `>= 2` words) out of camera runs as searchable `slide` spans.
4. **Cross-Modal Attention (`attention.py`, when `use_attention = true`):** Pure-NumPy, training-free attention combining:
   - *Gaussian-Tapered Foote Self-Attention (`O(N)`)* over `2 fps` layout keys to catch slow cross-dissolves and coherent slide cutaways without shifting hard cuts;
   - *Dustbin & Differential Speech-to-Screen Cross-Attention* (SuperGlue null-sink logit + Softmax-1 + Differential Transformer noise cancellation over Corpus-IDF embeddings) to rescue brief spoken-grounded slides (*"on this chart"*) without hallucinating forced alignments; and
   - *Multi-Head Non-Local Span Self-Attention* (`Spatial`, `Chromatic`, `Lexical` heads) to propagate completed slide builds across speaker or demo cutaways while preserving intervening spans.
5. **Final `motion_share`:** Sums continuous non-speaker motion runs (`>= 5.0 s`); `motion_share >= 40%` triggers `motion_warning`.

### 4.3 `pepper` (`engines/video/pepper/`) — Speech + CV + LLM Chapter Planner
Executes four cached stages inside `work/shotdecider/`:
1. **Audio Evidence (`audio_worker.py`):** Aligns `ffdrive`'s spoken `Sentence` cues.
2. **Execution Plan (`profile_worker.py`):** Profiles `15 s` visual motion windows (computing `motion_share` from panning/continuous-action windows) and structures the talk into chapters via local Ollama (`llama3.1:8b` when reachable, else deterministic visual+audio fallback).
3. **Candidate Proposer (`proposer_worker.py`):** Proposes candidate screenshot moments aligned to chapter transitions and visual settles.
4. **Screenshot Decider (`decider_worker.py`):** Scores and accepts/rejects each candidate with logged `audit_reason`s, reads slide text while excluding subtitle bands, and emits non-overlapping `Shown` spans.

### 4.4 `saffron` (`engines/video/saffron/`) — Autonomous Agentic VLM Curator
Combines fast deterministic scanning with strictly budgeted calls (`max_vlm_calls`, default `12`) to a local Ollama vision-language model (`gemma4:e4b-it-qat`):
1. **Deterministic Scan & Build Pass (`scanner.py`, `arbiter.py`):** Finds the slide area, scans settled stretches (`>= min_stretch_s`), classifies frames while measuring Canny `edge_density`, and merges unambiguous progressive builds with zero model calls.
2. **Bounded VLM Arbiter (`vlm.py`, `speech_cues.py`):** Spends its `max_vlm_calls` budget only where deterministic vision is uncertain: (a) ambiguous build/chart transitions, (b) high-`edge_density` / low-OCR diagrams (`read_diagrams = true`), and (c) spoken visual pointers (*"as shown in this architecture diagram"*, `rescue_spoken_gaps = true`) occurring inside uncaptured gaps—falling back cleanly to deterministic rules if Ollama is offline.

---

## 5. Step 3d: Shared 5-Pass Companion-Deck & Geometric Slide Matcher (`match.py`)

Regardless of which `VideoEngine` captured a slide, `find_or_add_slide()` in `src/ffdrive/processing/match.py` matches it against every slide in PostgreSQL (`Catalogue`). Because PDFs and PPTX decks are ingested *before* recordings, matched frames become zero-byte pointers to crisp vector deck pages.

![Step 3d 5-pass companion-deck matching](diagrams/recording-pipeline-step3d-matching.png)

*Figure 7 — Five-pass priority cascade in `find_or_add_slide` (`docs/diagrams/recording-pipeline-step3d-matching.puml`).*

1. **Pass 1 — Direct `64`-Bit `dHash` (`<= 12` bits) & Corner Page-Number Normalization:** Compares `dHash` across all catalogued slides at once, stripping standalone corner page numbers so tiny missed footers never trigger a false `numbers_conflict` while body KPIs stay protected.
2. **Pass 2 — Authoritative Companion-Deck Homography (`only_deck=True`):** Runs **ORB / RootSIFT + Lowe ratio + `cv2.USAC_MAGSAC` homography** with convexity, tilt (`< 20°`), aspect (`0.60–1.65`), and visibility (`>= 75%`) checks, selecting the candidate page with **minimum `3x3` `_bt_diff_share`** (accurately matching Teams-framed and live red-inked slides even at global `pHash` distances `22–34`, and disambiguating progressive PDF pages).
3. **Pass 3 & Pass 4 — Recording-to-Recording Deduplication (`only_deck=False`):** Reuses slides shown earlier in the same talk or in another recording when no deck matches.
4. **Pass 5 — Genuinely New Slide:** Writes one lossless `data/slides/<uuid>.webp`, runs `2x` upscaled `ocr.read_closely()`, and logs `"partly read"` when `unread_share >= 35%` (dense schematics/diagrams).

---

## 6. Steps 4 & 5: Sentence Linking, Search Pieces & `.ffdrive` Package

![Steps 4 and 5 sentence linking and packaging](diagrams/recording-pipeline-step4-5-link-package.png)

*Figure 8 — Maximum-overlap sentence linking, outbox search indexing, and `.ffdrive` package layout (`docs/diagrams/recording-pipeline-step4-5-link-package.puml`).*

- **Step 4 (`processing/link.py` & `search/pieces.py`):** Assigns each `Sentence` to the `SLIDE` span with strictly largest positive temporal overlap (leaving speaker-only/blank talk unlinked rather than inventing a slide link), aligns sibling `.msg` Teams chat timestamps when present, and writes searchable `Piece` records + outbox events for OpenSearch.
- **Step 5 (`processing/package.py`):** Emits a portable, browser-readable `<stem>.ffdrive/` folder:
  - `manifest.json` — structured metadata, places, slide pointers, spans, and linked sentences
  - `content.md` — chronological Markdown reader interleaving slides and spoken words
  - `transcript.vtt` & `chapters.vtt` — standard WebVTT captions and slide jump markers
  - `audio.opus` *(Level B only)* — `16 kHz` mono `libopus` @ `20 kbit/s` VoIP (`~9 MB/hour`) for synchronized **Watch mode**
  - `slides/`, `thumbnails/`, `figures/` — portable lossless `.webp` assets (empty when all slides point to kept PDFs)

---

## 7. Verification & Redrawing Diagrams

- **Companion-Deck Benchmarks:** **`100%`** slide recovery on `Karlskrona` PDF & PPTX and `NSDI24 zhang-zili` (`27/27`), **`96.7%` frame / `100%` distinct slide designs** on `NSDI24 alquraan`, plus live Teams chrome + red presenter ink matching on Ericsson's `1.22 GB` recording.
- **Automated Suite:** Covered by **`1,158` Python (`pytest`) tests** and **`198` React/TypeScript (`vitest`) UI tests** (`1,356` tests total).

To regenerate all pipeline diagrams from source:

```bash
plantuml -tpng docs/diagrams/recording-pipeline-*.puml
```
