# Recording pipeline

This document shows how ffdrive turns a recording into a small searchable package, both end to end and inside each step. Every diagram is drawn with PlantUML (`plantuml -tpng docs/recording-pipeline-*.puml`) and matches the code in `src/ffdrive/processing/` and `src/ffdrive/engines/video/sections/`.

---

## 1. High-level end-to-end flow

`process_recording()` in `src/ffdrive/processing/recordings.py` runs five checkpointed steps. Finished steps (`speech`, `slides`, `package`) are recorded in PostgreSQL so an interrupted run resumes without repeating work, and identical content under another filename reuses the same SHA-256 source record.

![End-to-end recording pipeline](recording-pipeline-overview.png)

*Source: `docs/recording-pipeline-overview.puml`*

| Step | Module(s) | Input | Output |
|---|---|---|---|
| **1. Check & resume** | `core/probe.py`, `processing/recordings.py` | Raw recording file | Validated `MediaInfo`, SHA-256 `recording_id`, resumed `run_id` |
| **2. Speech** | `processing/transcripts.py`, `engines/speech/` | Embedded subtitles, sidecar `.vtt`/`.srt`, or 16 kHz mono WAV | Timestamped `Sentence` list (`work/<id>/sentences.json`) |
| **3. Slides & sections** | `engines/video/sections/`, `processing/match.py` | Video stream + `Catalogue` slides | Deduplicated `SlideSpan` rows, speaker thumbnails, `motion_warning` |
| **4. Link & index** | `processing/link.py`, `search/pieces.py` | `Sentence` list + `SlideSpan` rows | `LinkedSentence` rows + hybrid BM25/vector `Piece` records in PostgreSQL & OpenSearch |
| **5. Package** | `processing/package.py` | Catalogue rows + audio stream (Level B) | `<stem>.ffdrive/` (`manifest.json`, `content.md`, `transcript.vtt`, `chapters.vtt`, `slides/`, `thumbnails/`, optional `audio.opus`) |

---

## 2. Layer boundaries & `sections/` module DAG

`tests/test_structure.py` enforces strict import boundaries across `ffdrive`. Engines never touch PostgreSQL, OpenSearch, `processing/`, `web/` or `cli.py`, and inside `src/ffdrive/engines/video/sections/` the modules form a top-down acyclic graph:

![Recording architecture and sections module DAG](recording-pipeline-architecture.png)

*Source: `docs/recording-pipeline-architecture.puml`*

---

## 3. Steps 1 & 2: validation, checkpoints & speech extraction

Step 1 verifies stream headers and packet decodability before anything enters the catalogue, cleaning up partial rows if a file is unreadable. Step 2 prefers existing meeting transcripts (embedded subtitle tracks, then `.vtt`/`.srt` sidecars) before extracting a temporary 16 kHz mono WAV for Silero VAD + `faster-whisper` in an isolated worker process.

![Steps 1 and 2 in detail](recording-pipeline-step1-2-check-speech.png)

*Source: `docs/recording-pipeline-step1-2-check-speech.puml`*

---

## 4. Step 3a: 2 fps timeline scan, spectral masks & Viterbi regimes

`VideoSession` normalizes stream rotation (`90°` / `180°` / `270°`) and signed container `start_time` offsets. `decode_timeline_640` reads the video once in memory at `2 fps` (`<= 640 px` wide), suppresses codec keyframe pulses, oscillating clocks/spinners (`0.08–0.85 Hz` temporal FFT) and burned-in live caption bands, then decodes global `blank`, `static` and `dynamic` regimes with a 3-state Viterbi decoder and refines every cut at `12 fps`.

![Step 3a timeline scan and Viterbi regimes](recording-pipeline-step3a-timeline.png)

*Source: `docs/recording-pipeline-step3a-timeline.puml`*

---

## 5. Step 3b: slide localization, static holds & dynamic regimes

Each Viterbi section is analyzed according to its visual regime:

- **Static sections (`area.py`, `stretches.py`):** `split_static_by_structural_edges` splits mid-talk layout switches at `step - spread` local maxima; `locate_section_area` finds the slide frame while excluding active webcams; `extract_settled_stretches` captures `>= 3.0 s` holds and `recover_gap_subholds` recovers `>= 2.0 s` sub-holds inside `>= 4.5 s` multi-click gaps while ignoring `< 2.0 s` scrubs; `prepare_slide_crop` stores the untouched display crop in `FrameStash` and builds a background-median overlay-masked image for OCR.
- **Dynamic sections (`dynamic.py`):** localized PiP/embedded video (`<= 42%` area) on a still slide becomes `slide_with_motion`; YuNet 5-landmark faces with mouth-ROI motion (`> 1.8`) become `camera_people`; `<= 15 s` 0-face deck scrubs are dropped; structured scrolling text (`HPP >= 18.0`) becomes `motion_demo`.

![Step 3b slide localization and dynamic regimes](recording-pipeline-step3b-capture.png)

*Source: `docs/recording-pipeline-step3b-capture.puml`*

---

## 6. Step 3c: causal post-OCR ordering, build consolidation & cards

Once raw spans are collected, `SectionsEngine._analyze` runs six post-OCR stages in strict causal order so every downstream stage sees clean upstream labels:

1. **Dual-polarity OCR & speaker check:** parallel light + dark-UI (`luma < 85`) inverted OCR on the overlay-masked crops, followed by `is_live_speaker_shot` (`slide -> camera_people` when a prominent face has `< 5` crisp words).
2. **Blank span cleanup:** merge adjacent `blank` spans (`<= 0.6 s`).
3. **Slide build consolidation (`consolidate_spans`):** bridge `<= 6.0 s` speaker/blank occlusions between identical slides, merge `<= 0.6 s` adjacent duplicates, and fold progressive bullet, whiteboard-ink and purely additive multi-chart builds into the completed slide unless `numbers_conflict` fires.
4. **Camera-talk unification:** reclassify `< 3`-word `motion_demo` glitches in camera-dominated talks (`>= 20%` camera, `<= 2` slides) to `camera_people` and merge adjacent camera runs.
5. **Broadcast overlay card extraction (`extract_camera_overlay_cards`):** split `>= 4.0 s` camera runs when stationary Sobel text-box morphology finds stable lower-third or KPI title cards (`>= 2` words).
6. **Finalized `motion_share` & streaming `Shown`:** compute `motion_share` over finalized `>= 5.0 s` non-speaker motion runs (`>= 40%` triggers `motion_warning`) and stream `Shown` records lazily from `FrameStash`.

![Step 3c causal post-OCR consolidation](recording-pipeline-step3c-consolidate.png)

*Source: `docs/recording-pipeline-step3c-consolidate.puml`*

---

## 7. Step 3d: 5-pass Catalogue & companion-deck matching

For every captured slide, `find_or_add_slide` in `src/ffdrive/processing/match.py` searches the `Catalogue` (PDFs, PowerPoint decks, documents, pictures and earlier slides) in five passes so authoritative companion-deck pages always take precedence over lossy recording captures:

1. **Pass 1 — Direct `dHash` (`<= 12` bits) & lexical agreement:** checks raw deck text and corner `page_number`-stripped deck text (`_slide_texts`). Exact word matches return immediately; `"words wavered"` hits with `3x3` `_bt_diff_share <= 0.08` are ranked and held for Pass 2/3.
2. **Pass 2 — Companion-deck priority (`only_deck=True`):** returns `best_deck_waver`, or runs RootSIFT (`L1`-sqrt SIFT) + `cv2.USAC_MAGSAC` homography across candidate deck pages, enforcing convex chirality, `< 20°` tilt, aspect ratio `0.60–1.65` and `>= 75%` quad visibility, picking the deck page with **minimum `_bt_diff_share`** (disambiguating progressive PDF pages), preserving native OCR when the quad covers `>= 70%` of the frame, and verifying against deck text plus cached rendered-slide OCR and `<= 80 px` high-contrast stroke residuals.
3. **Pass 3 — Deferred recording waver:** returns `best_other_waver` when no deck page matched.
4. **Pass 4 — Geometric recording deduplication (`only_deck=False`):** matches windowed or skewed repeats of non-deck slides seen earlier.
5. **Pass 5 — New slide:** saves one lossless `.webp`, runs 2x upscaled `read_closely` (flagging `partly_read` when `unread_share >= 35%`), and inserts a new `Slide` row.

![Step 3d 5-pass companion-deck matching](recording-pipeline-step3d-matching.png)

*Source: `docs/recording-pipeline-step3d-matching.puml`*

---

## 8. Steps 4 & 5: sentence linking, search indexing & `.ffdrive` package

`link.py` joins same-slide spans `<= 0.5 s` apart and links each `Sentence` to the `SLIDE` span with strictly largest time overlap (leaving speech over speaker-only or blank stretches unlinked). `search/pieces.py` indexes the linked passages and slide text into PostgreSQL and OpenSearch (`EmbeddingGemma 2` + BM25), and `package.py` writes the `<stem>.ffdrive` folder at Level A (text + slides + thumbnails + WebVTT chapters/transcript) or Level B (adding `16 kHz` `20 kbit/s` VoIP `audio.opus`).

![Steps 4 and 5 sentence linking and packaging](recording-pipeline-step4-5-link-package.png)

*Source: `docs/recording-pipeline-step4-5-link-package.puml`*
