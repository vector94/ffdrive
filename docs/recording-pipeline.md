# ffdrive Recording Processing & Visual Sections Pipeline

*Technical Architecture & Step-by-Step Specification — Branch `video-sections`*

---

## Executive Summary

`ffdrive` turns long enterprise recordings—slide talks, Microsoft Teams and Zoom meetings, town-hall broadcasts, whiteboard sessions, and live terminal or software demos—into compact, self-contained `.ffdrive` packages (`98%–99.7%` smaller than the source video) while keeping every spoken sentence, every unique slide, exact numeric KPIs, and companion-deck links searchable offline.

This document specifies the complete **as-built recording pipeline**, from high-level orchestration down to every internal stage of the default `sections` video engine (`src/ffdrive/engines/video/sections/`) and the 5-pass companion-deck slide matcher (`src/ffdrive/processing/match.py`). Every diagram below is generated from its PlantUML source (`docs/recording-pipeline-*.puml`) and matches the production code and automated test suite (`893 passed` tests).

### Key Capabilities at a Glance

| Capability | How the Pipeline Achieves It |
|---|---|
| **Zero lost slides or numeric changes** | `3x3` cell Birchfield-Tomasi (`BT`) max-cell change detection + `numbers_conflict` lexical guard prevent template twins (`Q1 120k` vs `Q2 150k`) from ever merging. |
| **Meeting & broadcast resilience** | Spectral `0.08–0.85 Hz` FFT masks out ticking clocks/spinners; bottom-band churn masking ignores burned-in live captions; YuNet face + mouth-ROI motion separates live speakers from portrait photos on slides; Sobel morphology extracts broadcast lower-third and KPI overlay cards. |
| **Layout & progressive build awareness** | Peak-centered Sobel edge step detection splits mid-talk layout switches (e.g., full-screen deck to Teams chrome); `recover_gap_subholds` captures `>= 2.0 s` multi-click steps while ignoring `< 2.0 s` rapid scrubs; `consolidate_spans` folds bullet, live-ink, and additive chart builds into the completed slide. |
| **Authoritative companion-deck matching** | A 5-pass matcher combines `64`-bit `dHash`, corner page-number normalization, and RootSIFT + `cv2.USAC_MAGSAC` homography with minimum-`_bt_diff_share` selection to link skewed, letterboxed, or webcam-framed video slides directly to PDF and PowerPoint pages (`100%` on `Karlskrona` PDF/PPTX and `NSDI24 zhang-zili`, `96.7%` / `100%` distinct slide designs on `NSDI24 alquraan`). |
| **Bounded memory & crash-safe resume** | Single-pass `2 fps` `640 px` timeline scan in RAM + `FrameStash` lossless WebP disk-backed crops + PostgreSQL step checkpoints (`speech`, `slides`, `package`). |

---

## 1. End-to-End Recording Pipeline Overview

`process_recording()` in `src/ffdrive/processing/recordings.py` orchestrates five sequential, checkpointed phases. Completed checkpoints (`STEPS = ("speech", "slides", "package")`) are persisted in PostgreSQL (`Catalogue`) so an interrupted job resumes from the exact unfinished phase under the same `run_id`, rewriting only the log entries of re-executed steps.

![End-to-end recording pipeline](recording-pipeline-overview.png)

*Diagram 1 — High-level end-to-end flow (`docs/recording-pipeline-overview.puml`).*

### 1.1 Five-Step Dataflow Summary

| Step | Primary Module(s) | Inputs | Outputs | Resume Checkpoint |
|---|---|---|---|---|
| **1. Check & Validate** | `core/probe.py`, `processing/recordings.py` | Raw media path (`.mp4`, `.mov`, `.mkv`, `.webm`, `.avi`, `.wmv`, `.mp3`, `.m4a`, `.wav`, `.flac`, etc.) | Validated `MediaInfo`, content-addressed `recording_id` (by SHA-256), `work/<id>/` folder, active `run_id` | Implicit via `sources` row & `steps` table |
| **2. Speech to Text** | `processing/transcripts.py`, `engines/speech/` | Embedded text subtitle stream, sidecar `.vtt`/`.srt`, or extracted `16 kHz` mono PCM WAV | Timestamped `list[Sentence]` serialized to `work/<id>/sentences.json` + transcript audit log | `speech` |
| **3. Visual Sections & Slide Matching** | `engines/video/sections/`, `processing/match.py` | Video stream + `OcrEngine` + existing `Catalogue` slides (PDFs, PPTX decks, documents, earlier recordings) | Deduplicated `SlideSpan` rows (`SLIDE` & `SPEAKER_ONLY`), speaker `.webp` thumbnails, new `Slide` rows, `motion_warning` flag | `slides` |
| **4. Temporal Linking & Search Indexing** | `processing/link.py`, `search/pieces.py` | `sentences.json` + `SlideSpan` rows from `Catalogue` | `LinkedSentence` rows in PostgreSQL + hybrid BM25 & `EmbeddingGemma 2` vector `Piece` documents in OpenSearch | Grouped with `package` |
| **5. Package Generation** | `processing/package.py` | `Catalogue` metadata, spans, linked sentences, slide/thumbnail files, optional audio track | `<stem>.ffdrive/` (`manifest.json`, `content.md`, `transcript.vtt`, `chapters.vtt`, `slides/`, `thumbnails/`, `figures/`, optional `audio.opus`) + `PackageReport` | `package` |

### 1.2 Core End-to-End Guarantees

1. **Content-Addressed Identity (SHA-256):** Every input file is hashed over its full byte stream. If the same recording appears in two folders under different filenames (e.g., `Kickoff.mp4` and `Copy of Kickoff.mp4`), `catalogue.find_source_by_sha256()` reuses the canonical `recording_id` and avoids redundant transcription, OCR, and storage.
2. **Transactional Cleanup on Corrupt Media:** If `probe_media()`, subtitle extraction, audio extraction, or video decoding raises `UnreadableMediaError`, any newly created `recording` row, unreferenced slide files, and temporary `work/<id>/` directory are removed before the exception propagates.
3. **Monotonic Package Level Protection:** Package levels are ranked (`A < B < C`). Re-adding a recording already packaged at **Level B** (with `audio.opus` speech) while requesting **Level A** without `--force` preserves the existing Level B package so stored audio is never accidentally stripped.

---

## 2. Architectural Layers & `sections/` Module Dependency DAG

`ffdrive` enforces strict compile-time architectural boundaries in `tests/test_structure.py` by parsing the Python AST of every module under `src/ffdrive/`.

![Recording architecture and sections module DAG](recording-pipeline-architecture.png)

*Diagram 2 — System layer boundaries and the 9-module acyclic dependency graph inside `engines/video/sections/` (`docs/recording-pipeline-architecture.puml`).*

### 2.1 Four Structural Invariants (`tests/test_structure.py`)

1. **`core/` is self-contained:** `ffdrive.core.*` (`models.py`, `words.py`, `fingerprint.py`, `probe.py`, `readable.py`, `settings.py`) imports nothing outside `ffdrive.core`.
2. **Engines are pure signal/vision processors:** Every engine under `ffdrive.engines.<family>.<name>` may import only `ffdrive.core` (explicitly excluding `catalogue.py` and `db.py`), engine `interface.py` contracts, and its own engine folder. Engines never touch PostgreSQL, OpenSearch, file packaging, web routes, or CLI flags.
3. **Callers depend only on engine interfaces:** Modules outside `ffdrive.engines/` (`processing/recordings.py`, `processing/match.py`, etc.) import only `ffdrive.engines` (the loader) and `ffdrive.engines.<family>.interface`, never an engine's internal submodules.
4. **Zero heavy imports at CLI startup:** Importing `ffdrive.cli` loads none of `cv2`, `torch`, `pymupdf`, `pytesseract`, `scenedetect`, `faster_whisper`, or `sentence_transformers`. Because the speech worker spawns a fresh Python process through the CLI entrypoint, keeping CLI imports lightweight avoids library symbol collisions (such as OpenCV's bundled FFmpeg clashing with PyAV) and keeps CLI help/commands instantaneous.

### 2.2 Internal Responsibilities of `src/ffdrive/engines/video/sections/`

Inside `sections/`, dependencies flow strictly top-down with zero circular imports:

| Layer (Top -> Bottom) | Module | Single Responsibility |
|---|---|---|
| **Public Export** | `__init__.py` | Exports `Engine = SectionsEngine` for discovery by `ffdrive.engines`. |
| **Orchestrator** | `engine.py` | Coordinates timeline scan, static/dynamic section dispatch, strict 6-stage causal post-OCR processing, `motion_share` calculation, span sanitization, and lazy `Shown` streaming. |
| **Post-OCR Consolidation** | `builds.py` | Bridges short speaker/blank occlusions (`<= 6.0 s`), merges adjacent duplicates (`<= 0.6 s`), and folds progressive bullet, live-ink, and purely additive visual builds into the completed slide. |
| **Dynamic Classifier** | `dynamic.py` | Classifies Viterbi `dynamic` sections into `slide_with_motion` (localized PiP/embedded video on a static slide), `camera_people`, rapid scrub bursts (dropped), or `motion_demo`. |
| **Vision & OCR Detectors** | `detectors.py` | Thread-pooled dual-polarity OCR (`batch_polarity_read`), YuNet 5-landmark face + mouth-ROI motion (`is_live_speaker_shot`), and stationary Sobel morphology for broadcast lower-third/KPI cards (`extract_camera_overlay_cards`). |
| **Static Hold Extraction** | `stretches.py` | Extracts `>= 3.0 s` settled holds (`extract_settled_stretches`), recovers `>= 2.0 s` multi-click sub-holds (`recover_gap_subholds`), picks sharpest Laplacian timestamps (`select_sharpest_timestamp`), and manages disk-backed `FrameStash`. |
| **Spatial Geometry & Cropping** | `area.py` | Splits mid-talk layout switches (`split_static_by_structural_edges`), localizes the slide rectangle (`locate_section_area`), and produces clean display + overlay-masked OCR crops (`prepare_slide_crop`). |
| **Timeline & Viterbi** | `timeline.py` | Streams the video once at `2 fps` (`<= 640 px`), computes `3x3` BT cell scores, subtracts keyframe floors, builds FFT periodic & live-caption masks, decodes 3-state Viterbi regimes, and refines cuts at `12 fps`. |
| **Container & PTS I/O** | `session.py` | Wraps PyAV container access (`VideoSession`), display-matrix rotation (`90°`/`180°`/`270°`), signed `start_time` normalization, exact timestamp seeking, and keyframe packet indexing. |

---

## 3. Steps 1 & 2 in Detail: Validation, Checkpoints & Speech Extraction

![Steps 1 and 2 in detail](recording-pipeline-step1-2-check-speech.png)

*Diagram 3 — File validation, SHA-256 checkpoint resolution, and the 3-tier transcript/ASR cascade (`docs/recording-pipeline-step1-2-check-speech.puml`).*

### 3.1 Step 1: Media Validation & Checkpoint Resolution (`core/probe.py`, `recordings.py`)

1. **Path Normalization:** `recording`, `data_dir`, and `out_dir` are resolved to absolute paths immediately so stored pointers remain valid regardless of working directory and `ffmpeg` never misinterprets filenames beginning with `-` or containing `:` as CLI flags or protocol schemes.
2. **Stream & Packet Probe (`probe_media`):**
   - Runs `ffprobe` to inspect container duration, byte size, video stream presence, audio stream presence, and text subtitle tracks (explicitly ignoring bitmap subtitle formats such as DVD/PGS that cannot be read as UTF-8 text).
   - Verifies that declared streams actually decode valid packets rather than trusting container headers alone, raising `UnreadableMediaError` on truncated or corrupt files.
   - Computes the full-file SHA-256 digest in streaming chunks.
3. **Idempotent Resume State:**
   - Queries `STEPS = ("speech", "slides", "package")` in PostgreSQL.
   - If an earlier run stopped partway through (e.g., power loss after `speech` finished), `recordings.py` reuses `last_run_id`, clears partial log entries only for the unfinished steps (`LOGGED_AS`), and skips straight to `slides`.

### 3.2 Step 2: Three-Tier Speech Extraction (`_speech`)

`ffdrive` prioritizes authoritative existing transcripts before invoking neural speech recognition:

1. **Tier 1 — Embedded Subtitle Stream (`extract_subtitles`):** If the container carries a text subtitle stream (common in recorded Teams/Zoom sessions), `ffmpeg` extracts it to `work/<id>/subtitles.srt` and `load_transcript()` parses cues into `Sentence(start_s, end_s, text, speaker, unsure)` records.
2. **Tier 2 — Sidecar Transcript (`.vtt` / `.srt`):** Checks `<recording_stem>.vtt` and `<recording_stem>.srt` alongside the video, preserving WebVTT `<v Speaker Name>` voice tags when present.
3. **Tier 3 — Isolated Whisper Worker (`SpeechEngine.transcribe`):**
   - If the file has no audio track, returns `[]` (`source = "none"`).
   - Otherwise `extract_audio()` writes a `16 kHz` single-channel PCM WAV (`work/<id>/sound.wav`).
   - `SpeechEngine` runs `faster-whisper` (`Whisper large-v3-turbo` by default, or `tiny.en` when requested) inside a dedicated subprocess:
     - **Silero VAD** strips silence and background music before decoding so Whisper cannot hallucinate boilerplate phrases during silent screen shares.
     - **Unconditioned ~30 s windows** (`condition_on_previous_text=False`) ensure a single misheard phrase never cascades into a repetition loop.
     - **Word-level timestamps** split segments cleanly on sentence punctuation while keeping exact `start_s` and `end_s` bounds.
     - **Post-filter** collapses `3+` consecutive identical sentences (a classic Whisper failure mode) and sets `unsure=True` on low-log-probability segments rather than silently discarding spoken words.
   - A `try ... finally` block deletes `work/<id>/sound.wav` (~230 MB per 2-hour talk) immediately after transcription finishes or errors.

---

## 4. Step 3a in Detail: `2 fps` Timeline Scan, Spectral Masks & Viterbi Regimes

Traditional scene detectors average pixel differences across the entire frame, which fails in two opposite directions on enterprise talks:
- **Under-segmentation:** A slide where only one KPI number changes (`120k` -> `150k`) alters `< 0.2%` of pixels and is missed completely.
- **Over-segmentation:** A ticking corner clock, a spinning "recording" indicator, burned-in live captions, or periodic H.264/HEVC keyframe breathing triggers dozens of false cuts.

Step 3a solves both in a single bounded-memory pass (`session.py` + `timeline.py`).

![Step 3a timeline scan and Viterbi regimes](recording-pipeline-step3a-timeline.png)

*Diagram 4 — Rotation-normalized `2 fps` scan, nuisance masking, and 3-state Viterbi regime decoding (`docs/recording-pipeline-step3a-timeline.puml`).*

### 4.1 Container Normalization (`VideoSession`)

- Reads container display-matrix metadata (`90°`, `180°`, `270°`) so portrait smartphone field demos are rotated upright before any feature computation or cropping.
- Normalizes signed non-zero stream `start_time` offsets so timestamps align identically between audio (`ffmpeg`) and video (`PyAV`).
- Builds an in-memory packet keyframe timestamp list so downstream stages can distinguish genuine visual edits from periodic codec I-frame quantization pulses and seek cleanly on sparse-keyframe or 1-frame-per-slide screen recordings.

### 4.2 Noise-Robust Change Scoring & Nuisance Masks (`timeline.py`)

1. **Single-Pass `2.0 fps` `640 px` Stream (`decode_timeline_640`):** Decodes grayscale frames downscaled to at most `640 px` on the long side, writing zero temporary images to disk.
2. **Chunked `3x3` Birchfield-Tomasi (`BT`) Cell Differences:**
   - Instead of raw `|I_t - I_{t-1}|`, BT measures intensity change against the local `[min, max]` envelope interpolated half a pixel toward neighbors, eliminating sub-pixel resampler and chroma-subsampling shimmer.
   - Partitioning the frame into a `3x3` grid and tracking **max-cell** activity alongside global activity makes a tiny localized text or digit change stand out clearly against codec background noise.
3. **Keyframe Quantization Floor Subtraction:** Estimates the baseline BT pulse at non-cut I-frames and subtracts that compression floor from frame-to-frame scores (vital at heavy compression such as `CRF 38`).
4. **Batched `4096`-Pixel Temporal FFT Periodic Mask:** Computes real FFT power spectra along the time axis in `4096`-pixel chunks and masks pixels with concentrated periodic energy between `0.08 Hz` and `0.85 Hz` (status-bar clocks updating once per minute/second, blinking terminal cursors, UI loading spinners).
5. **Burned-In Live Caption Strip Mask:** Detects bottom horizontal bands exhibiting continuous high-frequency text churn while the upper `75%` of the frame remains static, masking out live Teams/Zoom closed captions so they neither split slide holds nor pollute OCR.
6. **Whole-Frame Blank Screen Flag:** Flags frames with near-uniform luminance (`p99 - p1 <= 12`) and negligible gradient energy—catching black screens, white flashes, and `"Connecting..."` placeholders **before** any border crop could zoom into a single status word.

### 4.3 3-State Viterbi Decoder & `12 fps` Cut Refinement

- Combines masked change share, **Spatial Connectedness / Flatness (`SCC`)**, and **Horizontal Projection Profile (`HPP`)** text-line comb strength into emission log-likelihoods over three states: **`blank`**, **`static`**, and **`dynamic`**.
- Dynamic programming (**Viterbi**) finds the globally most probable state sequence, preventing single-frame encoder glitches or mouse-pointer crossings from shattering a static slide hold.
- **`refine_boundary_pts` (`12 fps`):** Around each Viterbi state transition (`+/- 0.6 s`), seeks locally at `12 fps` to snap section boundaries to the exact frame where the visual transition begins or settles—achieving `~83 ms` boundary precision at `2 fps` global decode cost.

---

## 5. Step 3b in Detail: Slide Localization, Static Holds & Dynamic Regimes

Each `TimelineSection` from Step 3a is routed to its regime-specific analyzer (`area.py`, `stretches.py`, `dynamic.py`).

![Step 3b slide localization and dynamic regimes](recording-pipeline-step3b-capture.png)

*Diagram 5 — Static layout splitting, slide-box localization, multi-click sub-hold recovery, and dynamic regime classification (`docs/recording-pipeline-step3b-capture.puml`).*

### 5.1 Static Section Pipeline (`area.py`, `stretches.py`)

1. **Peak-Centered Structural Layout Split (`split_static_by_structural_edges`):**
   - A single static Viterbi section may contain a mid-talk layout change—for example, a presenter exiting full-screen slideshow into a Teams window with a sidebar and webcam dock without enough prolonged motion to trigger a `dynamic` state.
   - Computes persistent Sobel structural edge maps over sliding windows and evaluates **`score = step - spread`**, where `step` measures the edge change across the candidate cut and `spread` measures internal edge variance inside each half.
   - Detecting strict **local maxima** of `step - spread` places the split on the exact frame of the layout switch (preventing early cuts where the pre-transition window would still contain old layout frames) and recurses cleanly when multiple layout switches occur.
2. **Slide Rectangle Localization (`locate_section_area`):**
   - Masks out persistent high-variance webcam/PiP zones and nuisance-masked pixels.
   - Searches three geometric hypotheses from most specific to broadest:
     1. **`framed`:** A crisp slide-proportioned rectangular border (e.g., PowerPoint slide canvas inside an editor or Teams stage).
     2. **`groups`:** Active changing content blocks grown outward over a uniform slide background until hitting chrome/toolbars.
     3. **`whole picture`:** Full-bleed slide sharing after stripping black letterbox/pillarbox bars.
3. **Settled Holds (`extract_settled_stretches`) & Multi-Click Gap Recovery (`recover_gap_subholds`):**
   - Primary pass extracts intervals inside the localized slide box that remain settled for **`>= 3.0 s`** (absorbing `0.5–1.0 s` cross-dissolve fades cleanly).
   - **Multi-click gap recovery (`recover_gap_subholds`):** In technical talks, presenters frequently click through 2–3 dense slides or build states at `2.0–2.9 s` each, creating a combined gap **`>= 4.5 s`** between `>= 3.0 s` anchors. `recover_gap_subholds` inspects inter-stretch gaps `>= 4.5 s` and recovers genuine settled holds **`>= 2.0 s`**, while still rejecting **`< 2.0 s`** rapid Q&A deck scrubs. Gaps filled with continuous scrolling UI activity are emitted as `motion_demo` spans instead of being silently dropped.
4. **Sharpest Timestamp & Unified Crop Preparation (`select_sharpest_timestamp` + `prepare_slide_crop`):**
   - Evaluates frames near the settled tail of each hold (so progressive fade-ins have completed, while stopping safely before the outgoing transition begins) and picks the frame maximizing **Laplacian sharpness variance**.
   - Decodes that single timestamp at full native video resolution and runs **`prepare_slide_crop`**:
     - Stores the **untouched display crop** in **`FrameStash`** (lossless `.webp` on disk under `work/<id>/stash/`, keeping Python heap memory flat regardless of video length).
     - Builds a **separate OCR image** in which localized moving overlays (such as a corner speaker PiP overlapping a full-bleed slide) are filled with the slide's background median color so webcam faces, shirts, or name tags never inject garbage OCR tokens.

### 5.2 Dynamic Section Pipeline (`dynamic.py`: `analyze_dynamic_segment`)

When Viterbi labels a section `dynamic`, `analyze_dynamic_segment` determines *why* the screen is moving:

1. **Localized Motion on a Static Slide (`slide_with_motion`):** If motion is confined to **`<= 42%`** of the frame (e.g., an embedded video playing inside a slide, an animated diagram widget, or a large side-by-side speaker panel) while the surrounding slide canvas remains steady (`>= 3.0 s`), it localizes the slide area, masks the moving sub-rectangle via `prepare_slide_crop`, and emits a `slide` span so the slide is still captured and matched to its deck!
2. **Live Speaker Camera (`camera_people`):** Runs OpenCV's ONNX **YuNet** 5-landmark face detector across sampled frames and measures temporal optical/intensity variance inside the **mouth ROI** (`mouth_motion > 1.8`). Requiring mouth/facial motion separates a live talking person on camera from a static slide containing corporate portrait photography. Captures the sharpest frame for a compact speaker thumbnail.
3. **Rapid Q&A Slide Scrub Burst Rejection:** A short (`<= 15.0 s`) high-change full-screen burst with **zero faces** occurs when a speaker flips rapidly backward through 15 slides during Q&A to find a backup chart. Rejecting that transient scrub prevents false slides *and* avoids falsely inflating `motion_share`.
4. **Live Screen Demo / Terminal (`motion_demo`):** High horizontal text-line comb (`HPP >= 18.0`) or sustained structured UI motion (live IDE coding, `kubectl` log scrolling, browser workflows, 3D CAD rotation) is classified as `motion_demo`, feeding into the recording-level continuous-motion warning.

---

## 6. Step 3c in Detail: Strict Causal Post-OCR Ordering, Build Consolidation & Cards

Once Step 3b finishes collecting candidate spans across the recording, `SectionsEngine._analyze` (`engine.py`) executes six post-OCR stages in a **strict causal order**. Every stage depends on invariants established by the stage immediately before it.

![Step 3c causal post-OCR consolidation](recording-pipeline-step3c-consolidate.png)

*Diagram 6 — The 6-stage causal post-OCR pipeline in `SectionsEngine._analyze` (`docs/recording-pipeline-step3c-consolidate.puml`).*

### 6.1 Why Stage Order in Step 3c Is Strictly Causal

| Sub-Stage | Function(s) | What It Does | Why It Must Run at This Exact Position |
|---|---|---|---|
| **1. Dual-Polarity OCR & Speaker Check** | `batch_polarity_read`, `is_live_speaker_shot` | Runs parallel Tesseract OCR on masked slide crops; for dark screens (`mean luma < 85`), also runs inverted-polarity OCR and keeps the richer reading. Reclassifies static `slide -> camera_people` when a prominent YuNet face dominates and `< 5` crisp words exist. | **Must precede `consolidate_spans`:** If a static speaker shot remained labeled `slide`, Pass 3.1 of `consolidate_spans` could not bridge a speaker cut between two showings of the same slide, and Pass 3.3 might compare slide text against a face shot. |
| **2. Blank Span Cleanup** | `_merge_adjacent_kind("blank")` | Joins adjacent `blank` spans separated by `<= 0.6 s`. | Collapses multi-part black/loading transitions into a single span so Pass 3.1's `<= 6.0 s` occlusion bridge sees one contiguous gap. |
| **3. Slide Build & Occlusion Consolidation** | `consolidate_spans` (`builds.py`) | **3.1 Occlusion bridge (`<= 6.0 s`):** merges identical slides (`dHash <= 10`, words agree, no `numbers_conflict`) across a brief speaker/blank interruption.<br>**3.2 Dedup (`<= 0.6 s`):** merges back-to-back identical slides.<br>**3.3 Build join:** folds progressive bullet, whiteboard ink, and additive chart builds into the fuller slide. | **Must precede camera-card extraction:** Overlay cards extracted from a town-hall camera stream are distinct graphic callouts over a speaker and must not treat intervening long camera segments as slide occlusions. |
| **4. Camera-Talk Unification** | Low-word `motion_demo -> camera_people` + `_merge_adjacent_kind("camera_people")` | In camera-dominated talks (`camera >= 20%`, `<= 2` slides), reclassifies `< 3`-word `motion_demo` camera-pan glitches to `camera_people` and joins adjacent camera spans (`<= 0.6 s`). | **Must run after `is_live_speaker_shot` and before `extract_camera_overlay_cards`:** Unifying fragmented camera spans first gives `extract_camera_overlay_cards` uninterrupted `>= 4.0 s` camera runs, preventing a stationary broadcast graphic from being cut in half at a momentary camera pan. |
| **5. Broadcast Overlay Card Extraction** | `extract_camera_overlay_cards` (`detectors.py`) | Scans `camera_people` runs (`>= 4.0 s`) at `2 fps` using Sobel horizontal gradient morphology to detect stationary lower-third banners and KPI cards (`>= 2` crisp words), splitting those intervals into `slide` spans while leaving bare camera intervals as `speaker`. | **Must precede `compute_motion_share`:** Ensures extracted broadcast KPI cards are emitted as searchable `slide` spans and excluded from non-slide motion accounting. |
| **6. Finalized `motion_share` & Sanitization** | `compute_motion_share`, `_sanitize_spans` | Sums continuous non-speaker motion runs (`>= 5.0 s`) divided by recording duration (`>= 40%` sets `motion_warning`), enforces monotonic non-overlapping `[start_s, end_s]`, and streams `Shown` items lazily. | **Must run last:** Only after every `slide <-> camera_people <-> motion_demo` reclassification is final does `motion_share` accurately reflect true screen-demo motion. |

### 6.2 Deep Dive: Safe Progressive & Additive Visual Build Consolidation (`builds.py`)

Joining build steps saves redundant slide images, but naive build merging can destroy information if a speaker replaces Chart A with Chart B under the same slide title. `consolidate_spans` enforces three strict safety gates before folding span $A$ into span $B$:

1. **Numeric Integrity Guard (`numbers_conflict`):** Extracts all numeric and alphanumeric tokens (`Q1`, `120k`, `4490`, `3.5%`, `FY26`, `Rev B`). If $A$ contains any number token absent from $B$ (and $B$ also has numbers), merging is **unconditionally forbidden**.
2. **Lexical + Canny Edge Inclusion Build:** When $A$'s words are a subset of $B$'s words (`words_subset`) **and** at least **`72%`** of $A$'s dilated Canny edge strokes remain present at the same pixel locations in $B$, $A$ is a classic bullet reveal or live whiteboard ink addition and merges into $B$.
3. **Purely Additive Visual / Multi-Chart Build (`_is_purely_additive_visual_build`):** On slides where a second diagram or chart appears alongside the first, OCR noise on dense axis labels can cause strict `words_subset` to waver slightly. `_is_purely_additive_visual_build` safely merges such builds if and only if:
   - Both frames share the same slide title line (`>= 2` shared title words),
   - `numbers_conflict` is `False`,
   - At most **`<= 2.0%`** of $A$'s Canny strokes disappear in $B$ (proving nothing on $A$ was erased or replaced), and
   - $B$ adds substantial new visual content (**`>= 12%`** new strokes relative to $A$ and at least **`10x`** more added strokes than disappeared strokes).

---

## 7. Step 3d in Detail: 5-Pass Companion-Deck & Geometric Slide Matching

When `SectionsEngine` yields `Shown(kind="slide", picture, text)`, `recordings.py` calls `find_or_add_slide` in `src/ffdrive/processing/match.py` against all slides currently in PostgreSQL (`Catalogue`).

Because PDFs, PowerPoint decks, documents, and standalone images are processed *before* recordings when adding a folder, their clean vector-rendered pages (`page_number is not None`) already sit in the `Catalogue`. Matching a recording capture to its companion-deck page yields two major wins:
1. **Zero extra image bytes** for PDF/document slides (stored as `{path, page}` pointers), and
2. **Clean native text and speaker notes** instead of lossy video OCR.

![Step 3d 5-pass companion-deck matching](recording-pipeline-step3d-matching.png)

*Diagram 7 — Five-pass priority cascade in `find_or_add_slide` (`docs/recording-pipeline-step3d-matching.puml`).*

### 7.1 Why Five Ordered Passes Are Necessary

In real conference and enterprise recordings, a slide deck is rarely pixel-identical to its PDF:
- Video conferencing UIs add letterboxing, window title bars, rounded stage corners, or slight aspect scaling, shifting perceptual hashes beyond `12` bits.
- Corner slide numbers in PDFs (`14`, `27`) are often `8–10 px` tall at `360p`/`720p` and missed by video OCR, or covered by a corner webcam.
- Progressive PDF exports contain multiple pages with identical layouts where each page adds one bullet or highlight box.
- A slide shown twice in the same talk (e.g., `00:12:00` and `00:44:00`) must still match the **PDF page**, not merely deduplicate against its own earlier lossy video frame.

The 5-pass cascade resolves each of these systematically:

#### Pass 1 — Direct `64`-Bit `dHash` (`<= 12` bits) & Corner Page-Number Normalization
- Computes the `64`-bit difference hash (`dHash`) of the captured slide and compares Hamming distance against all `Catalogue` slides (`<= 12` bits).
- **`_slide_texts(slide)`:** For deck slides (`page_number is not None`), tests lexical agreement against both the raw deck text and a variant stripping a standalone leading or trailing token equal to `str(slide.page_number)`. Thus a missed tiny footer page number never causes a false `numbers_conflict`, while genuine body numbers (`120k` vs `150k`) remain strictly protected.
- Exact `"words agree"` and `"few words, close fingerprint"` (`dHash <= 4`) matches return immediately (sorting deck slides ahead of recording slides at equal distance).
- `"words wavered"` candidates whose `3x3` Birchfield-Tomasi visual residual **`_bt_diff_share <= 0.08`** are **deferred** into two separate buckets—`best_deck_waver` and `best_other_waver`—ranked by `_bt_diff_share`.

#### Pass 2 — Authoritative Companion-Deck Priority (`only_deck=True`)
- If `best_deck_waver` was found in Pass 1, returns that deck page immediately.
- Otherwise runs **`_match_geometrically(..., only_deck=True)`**:
  1. **RootSIFT + Lowe Ratio (`0.78`) + `cv2.USAC_MAGSAC`:** Computes `L1`-normalized square-root SIFT descriptors (RootSIFT) on the capture and cached deck renders, filters descriptor matches by Lowe's `0.78` ratio test, and estimates a projective homography with `cv2.USAC_MAGSAC` (`>= 12` inliers and `>= 22%` inlier ratio).
  2. **Geometric Sanity Guards:** Rejects degenerate warps unless the projected deck quad has positive convex chirality, `< 20°` rotation tilt, aspect ratio distortion within `[0.60, 1.65]`, area `>= 12%` of the frame, and `>= 75%` visibility inside the captured image.
  3. **Minimum-`_bt_diff_share` Selection Across Progressive Deck Pages:** Rather than greedy early stopping on the first homography hit, warps the capture into the canonical coordinate frame of *every* geometrically valid deck candidate (short-circuiting only at near-zero residual `< 0.0005`) and evaluates candidates in ascending order of **`_bt_diff_share`** inside the visible overlap mask. On progressive PDF builds where pages 11, 12, and 13 share `95%` of their SIFT keypoints, pixel-level `_bt_diff_share` pinpoints the exact build state (`0.10%` vs `0.20%`).
  4. **Native Capture OCR Preservation:** When the projected deck quad already covers `>= 70%` of the captured frame (near-full-bleed slide), preserves the capture's crisp native-resolution OCR instead of re-reading a bilinearly resampled warp.
  5. **Rendered-Slide OCR & `<= 80 px` High-Contrast Stroke Guard:** PDF text extraction (`PyMuPDF`) occasionally omits vector text embedded inside imported SVG/EPS figures or emits ligatures differently from Tesseract. `_match_geometrically` caches OCR on the rendered deck image (`_read_rendered_picture`) and accepts `"words wavered"` alignments when **`_bt_diff_share <= 0.06`** and high-contrast grayscale differences (`> 80` luma after `3x3` blur) cover **`<= 80` pixels** on a `320x180` grid—guaranteeing not even a single short word or number differs visually. Partial progressive build captures (`words_subset`, no `numbers_conflict`, Canny edge inclusion `>= 0.72` or `_bt_diff_share <= 0.08`) also link cleanly to their complete deck slide.

#### Pass 3 & Pass 4 — Recording-to-Recording Deduplication (`only_deck=False`)
- Only if **no** companion-deck slide matched in Pass 1 or Pass 2 does `find_or_add_slide` fall back to `best_other_waver` (Pass 3) or `_match_geometrically(..., only_deck=False)` (Pass 4) to deduplicate repeated slides captured earlier in the same talk or in another recording.

#### Pass 5 — Genuinely New Slide Creation
- Saves one lossless WebP image to `data/slides/<uuid>.webp`.
- Runs **`ocr.read_closely(picture)`** (2x upscaled high-detail Tesseract pass) to store `read_text`, computing **`unread_share`**—the share of intricate drawn edge content not covered by recognized text boxes. If `unread_share >= 0.35` (complex architecture diagrams, schematics, dense plots), logs a `"partly read"` flag so the user's **Check** tab highlights visual-heavy slides.

---

## 8. Steps 4 & 5 in Detail: Sentence Linking, Search Pieces & `.ffdrive` Package

![Steps 4 and 5 sentence linking and packaging](recording-pipeline-step4-5-link-package.png)

*Diagram 8 — Temporal overlap linking, hybrid OpenSearch piece indexing, and `.ffdrive` package construction (`docs/recording-pipeline-step4-5-link-package.puml`).*

### 8.1 Step 4: Temporal Overlap Linking (`processing/link.py`)

1. **Adjacent Span Joining (`merge_adjacent`):** Joins consecutive `SlideSpan` rows with identical `(slide_id, kind)` separated by **`<= 0.5 s`**.
2. **Maximum-Overlap Assignment (`link`):**
   - Considers only `ScreenKind.SLIDE` spans (never attaching sentences to `SPEAKER_ONLY` thumbnails).
   - For each `Sentence(start_s, end_s, ...)`, computes exact temporal intersection `min(sentence.end_s, span.end_s) - max(sentence.start_s, span.start_s)` (or point containment `[start_s, end_s)` for zero-duration cues).
   - Assigns the `slide_id` with **strictly largest positive overlap** (`overlap > best_overlap`), so exact `50/50` boundary ties stay deterministically with the earlier slide.
   - Sentences spoken strictly during `SPEAKER_ONLY` intros, Q&A camera views, or `BLANK` transitions receive **`slide_id = None`**, preserving chronological truth in `content.md` without fabricating a slide link.

### 8.2 Hybrid Search Indexing (`search/pieces.py`)

`rebuild_pieces(catalogue, recording_id)` runs immediately before packaging so recordings become searchable as soon as linking completes:
- Groups each slide's Showing (`text`, `read_text`, deck `notes`, plus the spoken `LinkedSentence`s linked to that showing) and standalone unlinked spoken passages into structured **`Piece`** records in PostgreSQL.
- Indexes every `Piece` into **OpenSearch** with:
  - Exact keyword/code matching (catching telecom identifiers like `4490`, `EAB-26-014201`, `Cloud RAN`),
  - BM25 lexical scoring,
  - **`EmbeddingGemma 2`** `768`-dimensional semantic vectors for meaning and cross-modal slide search, and
  - Query-time **access control (`allowed_principals`)** and **revision superseding** (newer document revisions automatically take the place of older ones).

### 8.3 Step 5: Self-Contained `.ffdrive` Package Specification (`processing/package.py`)

Every processed file writes a uniform package directory `<out_dir>/<stem>.ffdrive/` (or `<stem> <sha256[:8]>.ffdrive/` when two distinct files share a stem):

```text
<stem>.ffdrive/
├── manifest.json       # Structured source metadata, storage places, slides, spans & linked sentences
├── content.md          # Human- & LLM-readable chronological document (slides interleaved with speech)
├── transcript.vtt      # Standard WebVTT timed captions (with speaker voice tags where known)
├── chapters.vtt        # Standard WebVTT slide chapter markers for instant player scrubbing
├── audio.opus          # [Level B only] 16 kHz mono libopus @ 20 kbit/s VBR VoIP (~9 MB / hour)
├── slides/             # Lossless .webp copies for recording-origin & PPTX slides (empty if all PDF pointers)
├── thumbnails/         # Compact .webp speaker-only thumbnails
└── figures/            # Embedded figures for document packages (empty for recordings)
```

**Why PDF pointers vs. PPTX/recording image copies differ by design (`_slide_entry`):**
- **PDF / Document / Image matches** write `{"pdf": {"path": "...", "page": N}}` without duplicating the page image, because clean-up never deletes the sole kept copy of a document.
- **Recording-origin slides and PPTX slides** include a portable `slides/<slide_id>.webp` copy inside every package that shows them, because clean-up may later downgrade or remove an earlier recording or `.pptx` file.

---

## 9. Reference Table of Pipeline Thresholds & Their Exact Purpose

Every parameter in `sections/` and `match.py` exists to prevent a concrete, tested failure mode:

| Stage | Parameter / Rule | Value | Failure Mode Prevented |
|---|---|---|---|
| **Step 3a** | Timeline decode rate & size | `2.0 fps`, `<= 640 px` | Bounds decode CPU & RAM while catching all `>= 2.0 s` visual holds |
| **Step 3a** | Periodic FFT band | `0.08 – 0.85 Hz` | Prevents status-bar clocks, timers & spinners from breaking static holds |
| **Step 3a** | Blank frame range | `p99 - p1 <= 12` | Drops dark/white/loading screens before border cropping can zoom into `"Connecting..."` |
| **Step 3a** | Boundary refinement | `12.0 fps` in `+/- 0.6 s` | Snaps cut timestamps to `~83 ms` accuracy without decoding the whole talk at `12 fps` |
| **Step 3b** | Primary settled hold | `>= 3.0 s` | Ignores `0.5–1.0 s` fades, window alt-tabs, and passing cursors |
| **Step 3b** | Multi-click gap sub-hold | `>= 2.0 s` in gaps `>= 4.5 s` | Recovers genuine `2.0–2.9 s` multi-click slides while still ignoring `< 2.0 s` Q&A scrubs |
| **Step 3b** | Localized motion slide cap | `<= 42%` frame area | Captures slides containing an embedded video or large side-by-side speaker webcam |
| **Step 3b** | YuNet mouth-ROI motion | `> 1.8` | Distinguishes a live talking speaker from a static slide showing photos of people |
| **Step 3b** | Rapid scrub burst cap | `<= 15.0 s`, `0` faces | Drops rapid Q&A slide-flipping bursts without triggering false `motion_warning` |
| **Step 3c** | Dark-UI dual-polarity OCR | `mean luma < 85` | Recovers light-on-dark terminal/IDE/dark-theme slide text missed by single-pass Tesseract |
| **Step 3c** | Occlusion bridge cap | `<= 6.0 s`, `dHash <= 10` | Bridges brief speaker cuts or blank flashes without merging distinct discussion sections |
| **Step 3c** | Lexical + edge build join | `words_subset` & `>= 72%` Canny | Joins bullet reveals & live ink while blocking chart replacements under a shared title |
| **Step 3c** | Additive visual build join | `<= 2%` erased, `>= 12%` & `>= 10x` added | Joins multi-chart progressive builds even when dense axis labels cause minor OCR jitter |
| **Step 3c** | Broadcast card run floor | `>= 4.0 s` camera, `>= 2` words | Extracts stable lower-third/KPI cards without false-firing on fleeting camera graphics |
| **Step 3c** | Recording `motion_warning` | `motion_share >= 40%` (`>= 5 s` runs) | Flags continuous screen demos (`kubectl` logs, live coding) where static slides are incomplete |
| **Step 3d** | Direct `dHash` window | `<= 12` / `64` bits | Fast O(N) candidate filter for unskewed full-frame slides |
| **Step 3d** | RootSIFT + `USAC_MAGSAC` | Lowe `0.78`, `>= 12` inliers, `>= 75%` visible | Aligns letterboxed, Teams-framed, or perspective-skewed slides to PDF/PPTX pages |
| **Step 3d** | Rendered waver stroke guard | `_bt_diff <= 0.06` & `<= 80 px` (`> 80` diff) | Accepts minor OCR wavering on matched deck slides while rejecting single-digit edits |
| **Step 3d** | Close-read diagram flag | `unread_share >= 35%` | Flags diagram-heavy new slides as `"partly read"` in the processing audit log |

---

## 10. Empirical Verification Summary

### 10.1 Real Companion-Deck Recovery Benchmarks

Tested end to end (`SectionsEngine` -> `find_or_add_slide` against ingested companion PDF and PPTX decks):

| Recording | Companion Deck | Distinct Deck Slides Matched | False Non-Deck Captures | Notes |
|---|---|---|---|---|
| `Karlskrona_5G_Cloud_RAN_Kickoff_Event.mp4` | `EAB-26-014201_5G_Cloud_RAN_Roadmap_RevB.pdf` | **`4 / 4` (`100.0%`)** | `0` | Exact 4 roadmap slides matched; speaker intro separated cleanly |
| `Karlskrona_5G_Cloud_RAN_Kickoff_Event.mp4` | `EAB-26-014201_5G_Cloud_RAN_Roadmap_RevB.pptx` | **`4 / 4` (`100.0%`)** | `0` | Matches LibreOffice-rendered PPTX slides + speaker notes |
| `NSDI24_zhang-zili-pipelining_talk.mp4` | `nsdi24_slides_zhang-zili-pipelining.pdf` (`27` pages) | **`27 / 27` (`100.0%`)** | `0` | Zero missed pages; progressive PDF build pages disambiguated via minimum `_bt_diff_share` |
| `NSDI24_alquraan_talk.mp4` | `nsdi24_slides_alquraan.pdf` (`30` pages) | **`29 / 30` (`96.7%`)** | `0` | **`100%` of distinct slide designs** (`p.14` is a `3.6 s` progressive build state consolidated into full `p.15`) |

### 10.2 Real Enterprise / Broadcast Vault & Adversarial Stress Suites

- **Real recordings verified (`0` crashes, `0` overlapping spans, `100%` monotonic bounds):**
  - *MS Teams Sprint Review ScreenShare*: Teams window chrome stripped; slide canvas isolated cleanly.
  - *TownHall Quarterly KPI Presentation*: Stationary broadcast KPI / lower-third cards split from live speaker camera via `extract_camera_overlay_cards`.
  - *K8s Telecom Log Debugging Session*: Continuous dark-terminal scrolling flagged with `motion_warning = True` (`motion_share >= 40%`) and dual-polarity dark-UI OCR.
  - *Ericsson Play 5G Cloud RAN Showcase*: Mixed camera + visual showcase segmented without false blank drops or duplicate frames.
- **7 Synthetic Adversarial Stress Scenarios (`T01`–`T07`):**
  - `T01`: Mid-talk layout switch (full-screen -> Teams side-by-side chrome) split on the exact transition frame.
  - `T02`: Slide with `25%`-area embedded video captured cleanly as `slide_with_motion` with moving video masked out of OCR.
  - `T03`: Progressive whiteboard ink strokes joined into final ink state, while board wipe + new drawing kept as a separate slide.
  - `T04`: Heavy `CRF 38` compression + ticking corner clock + single changed KPI digit (`120k` vs `150k`) kept strictly separate.
  - `T05`: Rapid `< 1.5 s` Q&A slide scrub ignored + `4 s` speaker cut bridged seamlessly across identical slides.
  - `T06`: Variable-frame-rate (`VFR`) + `21:9` ultrawide screen share normalized with exact PTS timing.
  - `T07`: `9:16` rotated portrait mobile field demo rotated upright and classified accurately.
- **Automated Test Suite:** `893 passed, 2 skipped` (`0` failures) across unit, integration, contract, and AST structure tests.

---

## 11. Redrawing the Diagrams

All diagrams in this document are maintained as text-based PlantUML sources in `docs/`:

```bash
plantuml -tpng docs/recording-pipeline-*.puml
```

| Diagram File | PlantUML Source | Scope |
|---|---|---|
| `docs/recording-pipeline-overview.png` | `docs/recording-pipeline-overview.puml` | End-to-end 5-step `process_recording` flow |
| `docs/recording-pipeline-architecture.png` | `docs/recording-pipeline-architecture.puml` | System layer boundaries & `sections/` 9-module DAG |
| `docs/recording-pipeline-step1-2-check-speech.png` | `docs/recording-pipeline-step1-2-check-speech.puml` | Step 1 media probe/checkpoints & Step 2 transcript/Whisper cascade |
| `docs/recording-pipeline-step3a-timeline.png` | `docs/recording-pipeline-step3a-timeline.puml` | Step 3a `2 fps` scan, `3x3` BT, FFT/caption masks & Viterbi |
| `docs/recording-pipeline-step3b-capture.png` | `docs/recording-pipeline-step3b-capture.puml` | Step 3b layout split, slide box, static holds & dynamic regimes |
| `docs/recording-pipeline-step3c-consolidate.png` | `docs/recording-pipeline-step3c-consolidate.puml` | Step 3c causal post-OCR ordering, build join & overlay cards |
| `docs/recording-pipeline-step3d-matching.png` | `docs/recording-pipeline-step3d-matching.puml` | Step 3d 5-pass `Catalogue` & RootSIFT/`USAC_MAGSAC` matching |
| `docs/recording-pipeline-step4-5-link-package.png` | `docs/recording-pipeline-step4-5-link-package.puml` | Step 4 sentence linking/OpenSearch & Step 5 `.ffdrive` package |
