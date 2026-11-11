# Process One Recording Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A command-line tool that takes one recording (plus the PDFs already in the catalogue) and produces its level A smaller version: slides with the times they were on screen, the spoken sentences linked to them, and a savings figure.

**Architecture:** A Python package `slimstore` with one module per processing step (check and take out sound, speech to text, find slides, link, package), a SQLite catalogue shared by all steps, and a thin `argparse` CLI. Speech to text runs in a separate process so its copy of ffmpeg's libraries never loads next to OpenCV's. Tests run against a small set of generated sample files whose slide timings are known exactly.

**Tech Stack:** Python 3.12, uv, ffmpeg/ffprobe, PySceneDetect 0.7.3 (OpenCV backend), OpenCV, imagehash, PyMuPDF, Tesseract via pytesseract, faster-whisper 1.2.1, SQLite, pytest.

**Spec:** `docs/requirements.md`, sections "Video processing (draft)", "Step 1 in detail", "Step 2 in detail", "Step 3 in detail", and the diagrams `docs/video-processing*.png`.

## Global Constraints

- Python `>=3.12,<3.13`, managed with uv; package in `src/slimstore/`; tests in `tests/`. numpy 2.0 or newer, for `np.bitwise_count`.
- English only: speech to text always uses `language="en"`.
- The tool only reads the recording and the PDFs. It never changes, moves or deletes them (requirement N1.5).
- Everything runs locally. The only network use is faster-whisper downloading its model once (requirement N2.1).
- Data lives in `./data` by default (already ignored by git); the catalogue is `data/catalogue.db`.
- Sound for speech to text: main sound track, one channel, 16,000 samples per second, 16-bit WAV, deleted after use.
- Step 3 writes no picture files except new slides, saved as lossless WebP.
- Values from the spec: shortest stretch 3.0 s; stretches longer than 120 s re-checked every 120 s; picture taken 0.5 s before a stretch ends; blank screens checked on the whole picture before borders are removed; a slide counts as the same only when the words agree.
- Starting values (the spec says these are tuned later on real recordings; keep each as a named module-level constant):
  - Spotting a slide change: compare pictures shrunk to 640 pixels wide in grey. A pixel has changed when it differs by more than 40 grey levels. The picture has changed when at least 20 pixels have changed. A new stretch starts only when the changed picture then stays the same for 3.0 s.
  - Finding the slide area: take 30 sample points spread evenly over the recording. At each point, compare the picture with the one 0.5 s later, in grey at 640 pixels wide, with the same changed-pixel test. A pixel that changes within those 0.5 s at 3 or more points is live video, such as a webcam, and is ignored, as is any face box found at 3 or more points. Pixels that change between neighbouring sample points, and are not live video, belong to the slides. If under 0.1% of pixels belong to the slides, the slide area is the whole picture.
  - Speaker-only thumbnail: 320 pixels wide, WebP.
  - Blank screen: at least 99% of pixels within 16 grey levels of the picture's median.
  - Black borders: remove edge rows and columns whose brightest pixel is at most 16; keep the crop only if at least 25% of the picture remains.
  - Speaker only: faces cover at least 12% of the picture and Tesseract finds at most 5 words.
  - Fingerprint candidates: Hamming distance at most 12 of 64 bits, found by comparing every fingerprint in the catalogue at once with numpy, so none is missed.
  - Same words: every number token equal, and word similarity at least 0.85. With fewer than 3 words on either side, the words give no answer, and the slides count as the same only at a fingerprint distance of at most 6.
  - Repeated sentences: a run of 3 or more identical consecutive sentences collapses to one.
  - A sentence is "unsure" when its words' mean probability is below 0.5.
- Commit messages: one-line subject, then a blank line and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

**Two decisions this plan adds to the spec:**
- **Our own change detector inside PySceneDetect.** PySceneDetect's built-in detectors average the change over the whole picture. Changing the text on a white slide moves that average far less than their default thresholds, and a slide where only a number changes (sample pages 3 and 4) moves it almost not at all. That slide would be merged into the next stretch and lost. PySceneDetect still reads the video, keeps the timing and applies the crop. Only the "has it changed?" test is ours. A false change is cheap, because pass 3 merges identical neighbours again; a missed change loses a slide.
- **Joining build steps.** A detector this sensitive turns each step of a slide whose points appear one by one into its own stretch. When a stretch's words are all contained in the next stretch's words, it is a build step and joins the next stretch. The spec's intent stays the same: the complete slide is what is kept.

**Out of scope for this plan** (in the spec, deferred to the next plan): picture comparison with EmbeddingGemma 2, speaker labels, joining moving content, special settings for code screens (not needed while slides are saved lossless), choosing lossy or lossless WebP (benchmarked on Ericsson's samples), levels B and C, search, and any screens.

## Review Focus

1. Running `process` twice on the same recording must not duplicate time spans, sentences or use counts. Pinned in Task 12.
2. File names with spaces must work everywhere. The main sample video is called `Kick off.mp4`, so every task that touches it covers this.
3. The last stretch ends at the very end of the video, where a picture 0.5 s before the end may not decode. PySceneDetect's `read()` returns `False`, not `None`, in that case. It must fall back and not crash. Pinned in Task 6.
4. A recording with no sound gives slides only, and one with no pictures gives sentences only. Pinned in Task 12.
5. A downloaded copy of a PDF with a different name, such as `Roadmap (1).pdf`, must not create duplicate slides. Pinned in Task 4.

---

### Task 1: Project setup and sample files with known answers

**Files:**
- Create: `pyproject.toml`, `src/slimstore/__init__.py`, `tests/conftest.py`, `tests/samples.py`, `tests/test_samples.py`
- Modify: `README.md` (add a "Development" section with the commands below)

**Interfaces:**
- Produces: the pytest session fixture `samples` returning `SampleSet`, and in `tests/samples.py`:
  - `ScheduleItem(label: str, start_s: float, end_s: float)`
  - `SampleSet(pdf: Path, pdf_copy: Path, video: Path, meeting: Path, video_no_audio: Path, audio_only: Path, subtitled: Path, broken: Path, schedule: list[ScheduleItem])`
  - `make_samples(dest: Path) -> SampleSet`

- [ ] **Step 1: Install ffmpeg**

Run: `brew install ffmpeg && ffmpeg -version | head -1`
Expected: a line starting `ffmpeg version`.

- [ ] **Step 2: Create `pyproject.toml`**

```toml
[project]
name = "slimstore"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = [
    "scenedetect>=0.7.3",
    "imagehash>=4.3.2",
    "pillow",
    "numpy",
    "pymupdf>=2.1",
    "pytesseract>=0.3.13",
    "faster-whisper>=1.2.1",
]

[project.scripts]
slimstore = "slimstore.cli:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[dependency-groups]
dev = ["pytest>=8.3"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["tests"]
markers = ["slow: downloads and runs a speech-to-text model"]
```

PySceneDetect already depends on `opencv-python`, so do not add another OpenCV package. Run `uv sync`.

- [ ] **Step 3: Write the failing tests in `tests/test_samples.py`**

```python
def test_sample_video_matches_schedule(samples):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(samples.video)], capture_output=True, text=True, check=True)
    assert abs(float(json.loads(out.stdout)["format"]["duration"]) - 60.0) < 0.5
    assert samples.video.name == "Kick off.mp4"
    assert [s.label for s in samples.schedule] == ["p1", "blank", "p2", "p3", "p4", "p2", "extra"]
    assert [(s.start_s, s.end_s) for s in samples.schedule][-1] == (52.0, 60.0)

def test_sample_pdf_and_its_copy(samples):
    assert pymupdf.open(samples.pdf).page_count == 4
    assert samples.pdf_copy.name == "Roadmap (1).pdf"
    assert samples.pdf_copy.read_bytes() == samples.pdf.read_bytes()

def test_other_samples(samples):
    assert samples.video_no_audio.exists() and samples.audio_only.exists() and samples.subtitled.exists()
    assert samples.meeting.name == "meeting.mp4"
    assert samples.broken.stat().st_size == 1024
```

- [ ] **Step 4: Run them to see them fail**

Run: `uv run pytest tests/test_samples.py -v`
Expected: errors, fixture `samples` not found.

- [ ] **Step 5: Implement `make_samples` in `tests/samples.py` and the fixture in `tests/conftest.py`**

The fixture is session-scoped (`tmp_path_factory.mktemp("samples")`) and skips when `ffmpeg` or `say` is missing. The samples mirror the example in the documents:

| Label | Seconds | Picture (1280×720) | Narration (`say -o`) |
|---|---|---|---|
| p1 | 0–10 | PDF page 1, letterboxed | "Welcome everyone to the project kickoff." |
| blank | 10–14 | black, with "Connecting..." in small white text at the bottom left | silence |
| p2 | 14–24 | PDF page 2 | "The launch moves to the second quarter." |
| p3 | 24–34 | PDF page 3 | "For quarter one the budget is one hundred and twenty thousand euro." |
| p4 | 34–44 | PDF page 4 | "For quarter two the budget grows to one hundred and fifty thousand euro." |
| p2 | 44–52 | PDF page 2 again | "Let us go back to the launch plan for a moment." |
| extra | 52–60 | a slide not in the PDF | "Thank you, any questions?" |

- `Roadmap.pdf`: 4 pages of 720×540 points (4:3), a 40-point title and a 24-point body line on each page:
  1. "Kickoff", "Welcome to the project kickoff"
  2. "Launch plan", "The launch moves to the second quarter"
  3. "Budget", "Quarter 1 budget is 120 thousand euro for the pilot team"
  4. "Budget", "Quarter 2 budget is 150 thousand euro for the pilot team"
- The extra slide is page 1 of a separate `extra.pdf`, which is not added to any catalogue: "Questions", "Thank you for listening".
- Each page is rendered at 960×720 pixels and centred on a black 1280×720 frame, so the video has black bars at the sides.
- Each segment is encoded at 10 pictures per second with libx264, yuv420p and AAC, its narration padded with silence to the segment's length. The blank segment's sound is silence from `anullsrc`. The segments are joined with ffmpeg's concat demuxer into `Kick off.mp4`.
- `Roadmap (1).pdf` is a byte copy. `no audio.mp4` is the video with `-an -c:v copy`. `audio only.m4a` is the sound with `-vn`. `subtitled.mp4` is the video plus a one-cue subtitle track (`mov_text`): 00:00:15.000 to 00:00:18.000, "The launch moves to the second quarter.". `broken.mp4` is 1024 random bytes.
- `meeting.mp4` looks like a meeting recording: `Kick off.mp4` shrunk to 960×540 and placed at x=40, y=100 on a dark 1280×720 background (colour 0x202020), with a static grey toolbar across the top 60 pixels and a webcam box at x=1010, y=510 (240×180) filled with noise that changes every picture. One ffmpeg command does it:
  `ffmpeg -i "Kick off.mp4" -f lavfi -i "color=c=gray:s=240x180:r=10,noise=alls=80:allf=t+u" -filter_complex "[0:v]scale=960:540,pad=1280:720:40:100:color=0x202020,drawbox=x=0:y=0:w=1280:h=60:color=0x404040:t=fill[bg];[bg][1:v]overlay=1010:510:shortest=1[v]" -map "[v]" -map 0:a -c:v libx264 -pix_fmt yuv420p -c:a copy meeting.mp4`
  Its slide (without the black bars) is at x 160 to 880, y 100 to 640.

- [ ] **Step 6: Run the tests to see them pass**

Run: `uv run pytest tests/test_samples.py -v`
Expected: 3 passed.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock src tests README.md
git commit -m "Add project setup and generated sample files with known slide timings" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Step 1, checking a recording and taking out the sound

**Files:**
- Create: `src/slimstore/probe.py`, `tests/test_probe.py`

**Interfaces:**
- Produces, in `slimstore.probe`:
  - `MediaInfo(path: Path, duration_s: float, size_bytes: int, has_video: bool, has_audio: bool, subtitle_streams: int, sha256: str)` (frozen dataclass)
  - `UnreadableMediaError(Exception)`, with attributes `path: Path` and `reason: str`
  - `probe_media(path: Path) -> MediaInfo`
  - `extract_audio(path: Path, out_wav: Path) -> Path`
  - `extract_subtitles(path: Path, out_srt: Path) -> Path | None`

- [ ] **Step 1: Write the failing tests**

```python
def test_probe_video_with_sound(samples):
    info = probe_media(samples.video)
    assert info.has_video and info.has_audio and info.subtitle_streams == 0
    assert abs(info.duration_s - 60.0) < 0.5
    assert info.size_bytes == samples.video.stat().st_size
    assert info.sha256 == hashlib.sha256(samples.video.read_bytes()).hexdigest()

def test_probe_video_without_sound(samples):
    info = probe_media(samples.video_no_audio)
    assert info.has_video and not info.has_audio

def test_probe_sound_only(samples):
    info = probe_media(samples.audio_only)
    assert info.has_audio and not info.has_video

def test_probe_broken_file(samples):
    with pytest.raises(UnreadableMediaError):
        probe_media(samples.broken)

def test_extract_audio_is_16k_mono(samples, tmp_path):
    wav = extract_audio(samples.video, tmp_path / "sound.wav")
    with wave.open(str(wav)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert abs(w.getnframes() / 16000 - 60.0) < 0.5

def test_extract_audio_leaves_the_recording_unchanged(samples, tmp_path):
    before = hashlib.sha256(samples.video.read_bytes()).hexdigest()
    extract_audio(samples.video, tmp_path / "sound.wav")
    assert hashlib.sha256(samples.video.read_bytes()).hexdigest() == before

def test_extract_subtitles(samples, tmp_path):
    assert extract_subtitles(samples.video, tmp_path / "none.srt") is None
    srt = extract_subtitles(samples.subtitled, tmp_path / "subs.srt")
    assert "The launch moves to the second quarter." in srt.read_text()
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_probe.py -v`
Expected: ImportError for `slimstore.probe`.

- [ ] **Step 3: Implement `slimstore/probe.py`**

`probe_media` runs `ffprobe -v error -show_streams -show_format -of json` and raises `UnreadableMediaError` on a non-zero exit or when there is no stream. It hashes the file in 1 MiB chunks. `extract_audio` runs `ffmpeg -y -i <in> -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le <out>`. `extract_subtitles` returns `None` when `subtitle_streams == 0`, and otherwise runs `ffmpeg -y -i <in> -map 0:s:0 <out.srt>`. Always pass arguments as a list, never through a shell, so paths with spaces work.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_probe.py -v`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/probe.py tests/test_probe.py
git commit -m "Add step 1: read a recording's details and take out its sound" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Fingerprints, shared types and the catalogue

**Files:**
- Create: `src/slimstore/models.py`, `src/slimstore/fingerprint.py`, `src/slimstore/catalogue.py`, `tests/test_fingerprint.py`, `tests/test_catalogue.py`

**Interfaces:**
- Produces, in `slimstore.models`:
  - `ScreenKind(StrEnum)` with the values `BLANK = "blank"`, `SPEAKER_ONLY = "speaker_only"` and `SLIDE = "slide"`
  - `Sentence(start_s: float, end_s: float, text: str, unsure: bool = False, speaker: str | None = None)` (frozen)
  - `SlideSpan(slide_id: int | None, kind: ScreenKind, start_s: float, end_s: float, thumbnail: Path | None = None)` (frozen)
  - `LinkedSentence(sentence: Sentence, slide_id: int | None)` (frozen)
  - `SlideRecord(id: int, origin_source_id: int, page_number: int | None, image_path: Path | None, phash: int, text: str, use_count: int)` (frozen)
- Produces, in `slimstore.fingerprint`:
  - `phash_of(image_bgr: np.ndarray) -> int`, a 64-bit integer from `imagehash.phash`
  - `hamming(a: int, b: int) -> int`
- Produces, in `slimstore.catalogue`, the class `Catalogue`:
  - `Catalogue.open(db_path: Path) -> Catalogue`, which creates the folder and the schema
  - `add_source(kind: Literal["pdf", "recording"], path: Path, size_bytes: int, sha256: str) -> int`, which returns the existing id for the same path and hash
  - `find_source_by_sha256(sha256: str) -> int | None`
  - `add_slide(origin_source_id: int, phash: int, text: str, page_number: int | None = None, image_path: Path | None = None) -> int`
  - `set_slide_image(slide_id: int, image_path: Path) -> None`
  - `get_slide(slide_id: int) -> SlideRecord`
  - `slides_of_source(source_id: int) -> list[int]`, in page order
  - `find_slides_by_fingerprint(phash: int, max_distance: int) -> list[tuple[int, int]]`, giving `(slide_id, distance)` sorted by distance and then by id
  - `add_span(recording_id: int, span: SlideSpan) -> None`
  - `spans_for(recording_id: int) -> list[SlideSpan]`, sorted by start time
  - `save_sentences(recording_id: int, linked: list[LinkedSentence]) -> None`, which replaces any earlier ones
  - `sentences_for(recording_id: int) -> list[LinkedSentence]`
  - `clear_recording_results(recording_id: int) -> None`
  - `mark_step_done(recording_id: int, step: str) -> None`, `step_done(recording_id: int, step: str) -> bool` and `clear_steps(recording_id: int) -> None`

Schema (SQLite, foreign keys on):

```sql
CREATE TABLE sources (id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('pdf','recording')),
  path TEXT NOT NULL, size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, UNIQUE (path, sha256));
CREATE TABLE slides (id INTEGER PRIMARY KEY, origin_source_id INTEGER NOT NULL REFERENCES sources(id),
  page_number INTEGER, image_path TEXT, phash TEXT NOT NULL, text TEXT NOT NULL,
  use_count INTEGER NOT NULL DEFAULT 1);
CREATE TABLE spans (id INTEGER PRIMARY KEY, recording_id INTEGER NOT NULL REFERENCES sources(id),
  slide_id INTEGER REFERENCES slides(id), kind TEXT NOT NULL, start_s REAL NOT NULL, end_s REAL NOT NULL,
  thumbnail TEXT);
CREATE TABLE sentences (id INTEGER PRIMARY KEY, recording_id INTEGER NOT NULL REFERENCES sources(id),
  start_s REAL NOT NULL, end_s REAL NOT NULL, text TEXT NOT NULL, unsure INTEGER NOT NULL,
  speaker TEXT, slide_id INTEGER REFERENCES slides(id));
CREATE TABLE steps (recording_id INTEGER NOT NULL REFERENCES sources(id), step TEXT NOT NULL,
  PRIMARY KEY (recording_id, step));
```

`phash` is stored as 16 hex digits, since SQLite integers are signed. A new slide's use count is 1, for its origin. `add_span` adds 1 the first time a given recording uses a slide that it is not the origin of. `clear_recording_results` deletes the recording's spans and sentences, gives back those use counts, and deletes slides whose origin is that recording.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_fingerprint.py
def test_identical_pictures_have_distance_zero():
    img = np.full((720, 960, 3), 255, np.uint8)
    cv2.putText(img, "Launch plan", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    assert hamming(phash_of(img), phash_of(img.copy())) == 0

def test_hamming_counts_differing_bits():
    assert hamming(0b1011, 0b0001) == 2 and hamming(2**63, 0) == 1

# tests/test_catalogue.py
def test_add_source_twice_gives_the_same_id(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    assert cat.add_source("pdf", Path("x.pdf"), 10, "ab") == cat.add_source("pdf", Path("x.pdf"), 10, "ab")
    assert cat.find_source_by_sha256("ab") is not None and cat.find_source_by_sha256("zz") is None

def test_fingerprint_search_is_sorted_and_limited(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); src = cat.add_source("pdf", Path("x.pdf"), 1, "a")
    near = cat.add_slide(src, 0b111, "near"); exact = cat.add_slide(src, 0, "exact"); cat.add_slide(src, 0xFFFF, "far")
    assert cat.find_slides_by_fingerprint(0, max_distance=12) == [(exact, 0), (near, 3)]

def test_use_count_counts_each_recording_once(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); pdf = cat.add_source("pdf", Path("x.pdf"), 1, "a")
    slide = cat.add_slide(pdf, 1, "Launch plan", page_number=2); rec = cat.add_source("recording", Path("r.mp4"), 1, "r")
    cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 0, 10)); cat.add_span(rec, SlideSpan(slide, ScreenKind.SLIDE, 20, 30))
    assert cat.get_slide(slide).use_count == 2
    cat.clear_recording_results(rec)
    assert cat.spans_for(rec) == [] and cat.get_slide(slide).use_count == 1

def test_sentences_and_steps(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); rec = cat.add_source("recording", Path("r.mp4"), 1, "r")
    linked = [LinkedSentence(Sentence(1.0, 2.0, "Hello.", speaker="Anna"), None)]
    cat.save_sentences(rec, linked); cat.save_sentences(rec, linked)
    assert cat.sentences_for(rec) == linked
    cat.mark_step_done(rec, "slides")
    assert cat.step_done(rec, "slides") and not cat.step_done(rec, "speech")
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_fingerprint.py tests/test_catalogue.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement the three modules**

`find_slides_by_fingerprint` compares the fingerprint with every slide at once: keep all `(id, phash)` pairs in a numpy `uint64` array, refreshed whenever a slide is added, then `np.bitwise_count(array ^ np.uint64(phash))`. This never misses a match, which an index split into parts can.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_fingerprint.py tests/test_catalogue.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/models.py src/slimstore/fingerprint.py src/slimstore/catalogue.py tests/test_fingerprint.py tests/test_catalogue.py
git commit -m "Add picture fingerprints, shared types and the SQLite catalogue with an exact fingerprint scan" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Adding PDFs to the catalogue

**Files:**
- Create: `src/slimstore/pdfs.py`, `tests/test_pdfs.py`

**Interfaces:**
- Consumes: `Catalogue` and `phash_of` (Task 3).
- Produces: `add_pdf(catalogue: Catalogue, pdf_path: Path, render_width: int = 960) -> list[int]`, the slide ids in page order.

- [ ] **Step 1: Write the failing tests**

```python
def test_one_slide_per_page(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert len(ids) == 4
    s = cat.get_slide(ids[1])
    assert s.page_number == 2 and s.image_path is None and s.use_count == 1
    assert "launch moves to the second quarter" in s.text.lower()

def test_adding_the_same_pdf_again_adds_nothing(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert add_pdf(cat, samples.pdf) == ids

def test_a_renamed_copy_is_recognised(samples, tmp_path):   # Review Focus 5
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert add_pdf(cat, samples.pdf_copy) == ids
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_pdfs.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `add_pdf`**

Hash the file. If `find_source_by_sha256` finds it, return `slides_of_source` for that source. Otherwise add the source, then for each page: render it with `pymupdf` to `render_width` pixels wide, convert it to a BGR array, take `phash_of`, take the text with `page.get_text()`, and `add_slide` with a 1-based `page_number` and no image path. The pointer to the PDF page is the slide.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_pdfs.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/pdfs.py tests/test_pdfs.py
git commit -m "Add PDFs to the catalogue, one slide per page, recognising renamed copies" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Finding the slide area

**Files:**
- Create: `src/slimstore/faces.py`, `src/slimstore/area.py`, `tests/test_area.py`

**Interfaces:**
- Produces, in `slimstore.faces`: `haar_faces(image_bgr: np.ndarray) -> list[tuple[int, int, int, int]]`, giving `(x, y, width, height)` boxes.
- Produces, in `slimstore.area`:
  - `SlideArea(box: tuple[int, int, int, int], ignore: np.ndarray | None)` (`@dataclass(eq=False)`). `box` is `(x0, y0, x1, y1)` in full-size pixels, with `x1` and `y1` exclusive. `ignore` is a boolean mask the size of the box, true where live video sits inside it, or `None` when there is none.
  - `slide_area_from_samples(samples: list[tuple[np.ndarray, np.ndarray]], *, face_boxes=haar_faces) -> SlideArea`. Each sample is the picture at a point and the picture 0.5 s later.
  - `find_slide_area(video: Path, *, points: int = 30, face_boxes=haar_faces) -> SlideArea`

- [ ] **Step 1: Write the failing tests**

```python
FONT = cv2.FONT_HERSHEY_SIMPLEX
TEXTS = ["Kickoff", "Launch plan", "Budget Q1", "Budget Q2", "Questions"] * 6

def meeting_samples(texts, *, webcam=True, slide=(160, 100, 880, 640)):
    rng = np.random.default_rng(0); out = []
    x0, y0, x1, y1 = slide
    for text in texts:
        a = np.full((720, 1280, 3), 0x20, np.uint8); a[:60] = 0x40; a[y0:y1, x0:x1] = 255
        cv2.putText(a, text, (x0 + 40, y0 + 200), FONT, 2, (0, 0, 0), 4)
        b = a.copy()
        if webcam:
            for f in (a, b):
                f[510:690, 1010:1250] = rng.integers(0, 255, (180, 240, 3), dtype=np.uint8)
        out.append((a, b))
    return out

def test_the_slide_is_found_and_the_webcam_left_out():
    area = slide_area_from_samples(meeting_samples(TEXTS), face_boxes=lambda f: [])
    assert area.box == pytest.approx((160, 100, 880, 640), abs=8)

def test_a_webcam_inside_a_full_screen_slide_is_ignored():
    area = slide_area_from_samples(meeting_samples(TEXTS, slide=(0, 0, 1280, 720)), face_boxes=lambda f: [])
    assert area.box == (0, 0, 1280, 720)
    assert area.ignore[600, 1100] and not area.ignore[300, 400]

def test_a_still_face_that_keeps_appearing_is_ignored():
    samples = meeting_samples(TEXTS, webcam=False, slide=(0, 0, 1280, 720))
    area = slide_area_from_samples(samples, face_boxes=lambda f: [(1010, 510, 240, 180)])
    assert area.ignore is not None and area.ignore[600, 1100]

def test_nothing_changing_gives_the_whole_picture():
    area = slide_area_from_samples(meeting_samples(["Same"] * 10, webcam=False), face_boxes=lambda f: [])
    assert area.box == (0, 0, 1280, 720) and area.ignore is None

def test_slide_area_of_the_meeting_sample(samples):
    assert find_slide_area(samples.meeting).box == pytest.approx((160, 100, 880, 640), abs=16)

def test_slide_area_of_the_plain_sample(samples):
    assert find_slide_area(samples.video).box == pytest.approx((160, 0, 1120, 720), abs=16)
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_area.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement the two modules**

`haar_faces` loads `cv2.data.haarcascades + "haarcascade_frontalface_default.xml"` once per process and runs `detectMultiScale(grey, 1.2, 5)`. `find_slide_area` reads the picture at each point `t` and at `t + 0.5` with `cv2.VideoCapture`, spreading the points evenly and keeping clear of the last second, then calls `slide_area_from_samples`. That function follows the starting values in Global Constraints:

```text
shrink every picture to 640 px wide, grey
live  = pixels that changed between a and b at >= 3 points, plus face boxes found at >= 3 points; widen by 8 px
slide = pixels that changed between the a pictures of neighbouring points at least once, and are not live
if slide covers < 0.1% of the picture: return the whole picture, ignore = None
box = bounding box of the slide pixels
median = per-pixel median of the a pictures
bg = most common grey level of median inside box, leaving out live pixels
until no side moves: move a side out by one pixel while, in the row or column just outside it,
    at least 90% of pixels are within 16 levels of bg or are live
scale the box back to full size; ignore = live pixels inside the box, scaled up, or None if there are none
```

Growing out over the slide's own background is what turns the bounding box of the changing text into the slide's real edges, whether those edges are a black bar, a meeting window or the edge of the picture.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_area.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/faces.py src/slimstore/area.py tests/test_area.py
git commit -m "Find the slide area of each recording and the live video to ignore" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Step 3, pass 1: finding the stretches and taking one picture each

**Files:**
- Create: `src/slimstore/stretches.py`, `tests/test_stretches.py`

**Interfaces:**
- Consumes: `SlideArea` and `find_slide_area` (Task 5).
- Produces, in `slimstore.stretches`:
  - `Stretch(start_s: float, end_s: float)` (frozen)
  - `Capture(stretch: Stretch, image: np.ndarray)`, a BGR picture (`@dataclass(eq=False)`, because it holds an array)
  - `changed(a: np.ndarray, b: np.ndarray, ignore: np.ndarray | None = None) -> bool`, for grey pictures of the same size, where `ignore` is true where differences do not count
  - `SlideChangeDetector(min_stretch_s: float = 3.0, ignore: np.ndarray | None = None)`, a `scenedetect.SceneDetector` subclass
  - `find_stretches(video: Path, *, area: SlideArea | None = None, min_stretch_s: float = 3.0, stats_csv: Path | None = None) -> list[Stretch]`
  - `split_long(stretches: list[Stretch], every_s: float = 120.0) -> list[Stretch]`
  - `capture(video: Path, stretches: list[Stretch], *, area: SlideArea | None = None, before_end_s: float = 0.5) -> list[Capture]`, with pictures cut to `area.box` when an area is given

- [ ] **Step 1: Write the failing tests**

```python
def test_stretches_follow_the_slide_changes(samples):
    # includes 34 s, where only "1" -> "2" and "120" -> "150" change on an otherwise identical slide
    got = find_stretches(samples.video)
    expected = [(s.start_s, s.end_s) for s in samples.schedule]
    assert len(got) == len(expected)
    for g, (a, b) in zip(got, expected):
        assert abs(g.start_s - a) <= 1.0 and abs(g.end_s - b) <= 1.0

def test_split_long():
    assert split_long([Stretch(0, 300)]) == [Stretch(0, 120), Stretch(120, 240), Stretch(240, 300)]
    assert split_long([Stretch(0, 50)]) == [Stretch(0, 50)]

def test_capture_takes_a_full_size_picture(samples):
    [cap] = capture(samples.video, [Stretch(14.0, 24.0)])
    assert cap.image.shape == (720, 1280, 3) and cap.image.mean() > 100

def test_capture_at_the_very_end_does_not_crash(samples):   # Review Focus 3
    assert len(capture(samples.video, [Stretch(52.0, 60.0)])) == 1

def test_capture_writes_no_files(samples, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    capture(samples.video, [Stretch(0.0, 10.0)])
    assert list(tmp_path.iterdir()) == []

def test_changed_ignores_masked_pixels():
    a = np.zeros((360, 640), np.uint8); b = a.copy(); b[300:340, 500:600] = 255
    mask = np.zeros_like(a, bool); mask[300:340, 500:600] = True
    assert changed(a, b) and not changed(a, b, mask)

def test_a_meeting_layout_gives_the_same_stretches(samples):
    got = find_stretches(samples.meeting, area=find_slide_area(samples.meeting))
    assert len(got) == len(samples.schedule)

def test_change_numbers_are_written_for_tuning(samples, tmp_path):
    find_stretches(samples.video, stats_csv=tmp_path / "changes.csv")
    rows = (tmp_path / "changes.csv").read_text().splitlines()
    assert rows[0] == "time_s,changed_pixels" and len(rows) > 500

def test_capture_cuts_out_the_slide_area(samples):
    area = find_slide_area(samples.meeting)
    [cap] = capture(samples.meeting, [Stretch(14.0, 24.0)], area=area)
    x0, y0, x1, y1 = area.box
    assert cap.image.shape[:2] == (y1 - y0, x1 - x0)
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_stretches.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement the module**

Use PySceneDetect's default OpenCV backend (`open_video(str(video))`), not PyAV. Set `SceneManager.auto_downscale = False`, because the detector shrinks the pictures itself, and set `crop` from `area.box` when an area is given (check whether 0.7.3 expects the last row and column to be inclusive). Add a `SlideChangeDetector` with `area.ignore`, which it shrinks once to its own picture size. When `stats_csv` is given, write one row per picture, `time_s,changed_pixels`, comparing with the current stretch's picture. Never use `frame_skip`: the spec rules it out. No change found means one stretch covering the whole video. `SlideChangeDetector.process_frame` follows the starting values in Global Constraints. Check the installed 0.7.3 signature of `process_frame`: it receives the frame's timecode and picture, and returns the list of cut timecodes.

```text
ref = grey picture of the current stretch; cand = None
for each frame (shrunk to 640 px wide, grey):
    if ref is None: ref = frame; continue
    if not changed(frame, ref): cand = None; continue          # same slide, or back to it
    if cand is None or changed(frame, cand): cand, since = frame, now; continue
    if now - since >= min_stretch_s: ref, cand = cand, None; emit cut at `since`
changed(a, b) = number of pixels with |a - b| > 40, outside `ignore`, is at least 20
``` In `capture`, seek to `max(start, end - before_end_s)`. When `read()` returns `False`, try `end - 1.0` and then `start`. Skip the stretch only if all three fail.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_stretches.py -v`
Expected: 9 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/stretches.py tests/test_stretches.py
git commit -m "Add step 3 pass 1: find the stretches with PySceneDetect and our slide change detector" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Step 3, pass 2: blank screens, black borders and speaker-only stretches

**Files:**
- Create: `src/slimstore/text.py`, `src/slimstore/screen.py`, `tests/test_screen.py`

**Interfaces:**
- Consumes: `ScreenKind` (Task 3), `haar_faces` (Task 5).
- Produces, in `slimstore.text`: `ocr_text(image_bgr: np.ndarray) -> str` (Tesseract, English) and `words_of(text: str) -> list[str]` (lowercase `[a-z0-9]+` tokens).
- Produces, in `slimstore.screen`:
  - `is_blank(image_bgr: np.ndarray) -> bool`
  - `remove_black_borders(image_bgr: np.ndarray) -> np.ndarray`
  - `save_thumbnail(image_bgr: np.ndarray, path: Path, width: int = 320) -> Path`, a WebP that keeps the picture's proportions and creates the folder
  - `classify(image_bgr, *, face_boxes=haar_faces, ocr=ocr_text) -> tuple[ScreenKind, np.ndarray]`, which returns the kind and the picture without borders (the original picture when blank)

- [ ] **Step 1: Write the failing tests**

```python
def black_with_small_text():
    img = np.zeros((720, 1280, 3), np.uint8)
    cv2.putText(img, "Connecting...", (20, 700), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return img

def letterboxed_title_slide():
    img = np.zeros((720, 1280, 3), np.uint8); img[:, 160:1120] = 255
    cv2.putText(img, "Title only", (300, 380), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    return img

def test_black_screen_with_small_text_is_blank():
    assert is_blank(black_with_small_text())

def test_title_only_slide_is_not_blank():
    assert not is_blank(letterboxed_title_slide())

def test_black_borders_are_removed():
    assert remove_black_borders(letterboxed_title_slide()).shape == (720, 960, 3)

def test_borders_stay_when_too_little_would_remain():
    img = black_with_small_text()
    assert remove_black_borders(img).shape == img.shape

def test_blank_is_decided_before_borders_are_removed():
    kind, _ = classify(black_with_small_text(), face_boxes=lambda i: [], ocr=lambda i: "Connecting")
    assert kind is ScreenKind.BLANK

def test_speaker_only_needs_faces_and_little_text():
    big_face = lambda i: [(0, 0, 500, 500)]
    assert classify(letterboxed_title_slide(), face_boxes=big_face, ocr=lambda i: "")[0] is ScreenKind.SPEAKER_ONLY
    team = "our team members are listed on this slide today"
    assert classify(letterboxed_title_slide(), face_boxes=big_face, ocr=lambda i: team)[0] is ScreenKind.SLIDE

def test_slide_comes_back_without_borders():
    kind, img = classify(letterboxed_title_slide(), face_boxes=lambda i: [], ocr=lambda i: "Title only")
    assert kind is ScreenKind.SLIDE and img.shape == (720, 960, 3)

def test_thumbnail_is_a_small_webp(tmp_path):
    p = save_thumbnail(letterboxed_title_slide(), tmp_path / "t" / "x.webp")
    im = Image.open(p)
    assert im.format == "WEBP" and im.size == (320, 180)

def test_ocr_reads_a_clear_slide():
    img = np.full((720, 960, 3), 255, np.uint8)
    cv2.putText(img, "Launch plan", (100, 360), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    assert "launch" in words_of(ocr_text(img))
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_screen.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement the two modules**

Use the starting values from Global Constraints as named constants. In `classify`: check for blank on the whole picture, then remove the borders, then compare the face area with the picture without borders. Run OCR only when the face share reaches 12%.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_screen.py -v`
Expected: 9 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/text.py src/slimstore/screen.py tests/test_screen.py
git commit -m "Add step 3 pass 2: drop blank screens, remove black borders, mark speaker-only stretches with a thumbnail" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Step 3, pass 3: looking for the same slide in the catalogue

**Files:**
- Create: `src/slimstore/match.py`, `tests/test_match.py`
- Modify: `src/slimstore/text.py` (add `same_words`)

**Interfaces:**
- Consumes: `Catalogue` and `phash_of` (Task 3), `add_pdf` (Task 4), `capture` and `Stretch` (Task 6), `classify` and `ocr_text` (Task 7).
- Produces:
  - `same_words(a: str, b: str) -> bool | None`, in `slimstore.text`
  - `SlideCandidate(stretch: Stretch, image: np.ndarray, text: str)` (`@dataclass(eq=False)`), in `slimstore.match`
  - `merge_builds(candidates: list[SlideCandidate]) -> list[SlideCandidate]`, in `slimstore.match`
  - `MatchResult(slide_id: int, found: bool)` (frozen), in `slimstore.match`
  - `find_or_add_slide(catalogue: Catalogue, recording_id: int, image_bgr: np.ndarray, text: str, *, slides_dir: Path) -> MatchResult`, in `slimstore.match`. The caller reads the text once, with `ocr_text`.

- [ ] **Step 1: Write the failing tests**

```python
def test_same_words_tolerates_an_ocr_slip():
    assert same_words("Launch plan The launch moves to the second quarter",
                      "launch plan the launch moves to the 2econd quarter") is True

def test_different_numbers_are_never_the_same():
    assert same_words("Budget Quarter 1 budget is 120 thousand euro for the pilot team",
                      "Budget Quarter 2 budget is 150 thousand euro for the pilot team") is False

def test_too_few_words_give_no_answer():
    assert same_words("Q&A", "Questions") is None

def cand(start, end, text):
    return SlideCandidate(Stretch(start, end), np.zeros((4, 4, 3), np.uint8), text)

def test_build_steps_join_the_complete_slide():
    out = merge_builds([cand(0, 5, "Plan first point"), cand(5, 9, "Plan first point second point"),
                        cand(9, 20, "Another slide entirely here")])
    assert [(c.stretch.start_s, c.stretch.end_s, c.text) for c in out] == [
        (0, 9, "Plan first point second point"), (9, 20, "Another slide entirely here")]

def test_changed_numbers_are_not_build_steps():
    a = cand(24, 34, "Budget Quarter 1 budget is 120 thousand euro for the pilot team")
    b = cand(34, 44, "Budget Quarter 2 budget is 150 thousand euro for the pilot team")
    assert merge_builds([a, b]) == [a, b]

def test_a_gap_stops_a_build():
    a, b = cand(0, 5, "plan first point"), cand(8, 12, "plan first point second point")
    assert merge_builds([a, b]) == [a, b]

def frame_at(samples, start, end):
    _, clean = classify(capture(samples.video, [Stretch(start, end)])[0].image)
    return clean

def test_a_pdf_slide_is_found_and_nothing_is_saved(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    rec = cat.add_source("recording", samples.video, 1, "r")
    img = frame_at(samples, 14.0, 24.0)
    res = find_or_add_slide(cat, rec, img, ocr_text(img), slides_dir=tmp_path / "slides")
    assert res == MatchResult(slide_id=ids[1], found=True)
    assert not (tmp_path / "slides").exists() or list((tmp_path / "slides").iterdir()) == []

def test_same_template_with_other_numbers_is_a_new_slide(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); pdf = cat.add_source("pdf", samples.pdf, 1, "p")
    q1 = frame_at(samples, 24.0, 34.0)
    cat.add_slide(pdf, phash_of(q1), ocr_text(q1), page_number=3)
    rec = cat.add_source("recording", samples.video, 1, "r")
    q2 = frame_at(samples, 34.0, 44.0)
    assert find_or_add_slide(cat, rec, q2, ocr_text(q2), slides_dir=tmp_path / "slides").found is False

def test_unknown_slide_is_saved_as_lossless_webp_and_found_next_time(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); rec = cat.add_source("recording", samples.video, 1, "r")
    img = frame_at(samples, 52.0, 60.0); text = ocr_text(img)
    first = find_or_add_slide(cat, rec, img, text, slides_dir=tmp_path / "slides")
    path = cat.get_slide(first.slide_id).image_path
    assert first.found is False and path == tmp_path / "slides" / f"{first.slide_id}.webp"
    assert Image.open(path).format == "WEBP"
    second = find_or_add_slide(cat, rec, img, text, slides_dir=tmp_path / "slides")
    assert second == MatchResult(slide_id=first.slide_id, found=True)
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_match.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `same_words`, `merge_builds` and `find_or_add_slide`**

`same_words`: if either side has fewer than 3 words, return `None`. If the number tokens (all digits) differ as multisets, return `False`. Otherwise return whether `2 × common / (len(a) + len(b)) ≥ 0.85`, counting common words as a multiset intersection. `merge_builds`: a candidate joins the one after it when that one starts within 0.5 s of its end, and its words are a smaller multiset contained in the next one's words. The joined candidate keeps the later picture and text and the earlier start. Chains of build steps join into one. `find_or_add_slide` goes through `find_slides_by_fingerprint(phash, 12)` in order. A candidate is the same when `same_words` is `True`, or when it is `None` and the distance is at most 6. On the first match, return found. Otherwise call `add_slide` with the recording as origin, save the picture as `slides_dir/<id>.webp` with Pillow (`lossless=True`), then call `set_slide_image`.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_match.py -v`
Expected: 9 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/match.py src/slimstore/text.py tests/test_match.py
git commit -m "Add step 3 pass 3: find the same slide in the catalogue, words must agree" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Step 2, speech to text

**Files:**
- Create: `src/slimstore/transcribe.py`, `tests/test_transcribe.py`

**Interfaces:**
- Consumes: `Sentence` (Task 3), `extract_audio` (Task 2, test only).
- Produces, in `slimstore.transcribe`:
  - `Word(start_s: float, end_s: float, text: str, probability: float)` (frozen)
  - `to_sentences(words: list[Word]) -> list[Sentence]`
  - `remove_repeats(sentences: list[Sentence]) -> list[Sentence]`
  - `load_transcript(path: Path) -> list[Sentence]`, for `.srt` and `.vtt`
  - `transcribe(wav: Path, *, model_name: str = "large-v3-turbo") -> list[Sentence]`
  - `transcribe_isolated(wav: Path, model_name: str) -> list[Sentence]`, the same result computed in a separate process

- [ ] **Step 1: Write the failing tests**

```python
def test_words_become_sentences_with_times():
    words = [Word(0.0, 0.4, "Welcome", 0.9), Word(0.4, 0.8, "everyone.", 0.9),
             Word(1.0, 1.3, "The", 0.4), Word(1.3, 1.9, "launch", 0.3), Word(1.9, 2.5, "moves.", 0.2)]
    s = to_sentences(words)
    assert [x.text for x in s] == ["Welcome everyone.", "The launch moves."]
    assert (s[0].start_s, s[0].end_s, s[1].start_s, s[1].end_s) == (0.0, 0.8, 1.0, 2.5)
    assert s[1].unsure and not s[0].unsure

def test_three_identical_sentences_in_a_row_collapse():
    s = [Sentence(i, i + 1, "Thank you.") for i in range(4)] + [Sentence(5, 6, "Bye.")]
    out = remove_repeats(s)
    assert [x.text for x in out] == ["Thank you.", "Bye."] and out[0].end_s == 4

def test_two_identical_sentences_are_kept():
    s = [Sentence(0, 1, "Yes."), Sentence(1, 2, "Yes.")]
    assert remove_repeats(s) == s

def test_load_vtt_keeps_speaker_names(tmp_path):
    p = tmp_path / "t.vtt"
    p.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:03.500\n<v Anna>The launch moves.</v>\n")
    assert load_transcript(p) == [Sentence(1.0, 3.5, "The launch moves.", speaker="Anna")]

def test_load_srt(tmp_path):
    p = tmp_path / "t.srt"
    p.write_text("1\n00:00:15,000 --> 00:00:18,000\nThe launch moves to the second quarter.\n")
    assert load_transcript(p) == [Sentence(15.0, 18.0, "The launch moves to the second quarter.")]

@pytest.mark.slow
def test_transcribe_the_sample(samples, tmp_path):
    out = transcribe_isolated(extract_audio(samples.video, tmp_path / "s.wav"), "tiny.en")
    text = " ".join(s.text.lower() for s in out)
    assert "launch" in text and "quarter" in text
    assert all(0 <= s.start_s < s.end_s <= 60.5 for s in out)
    assert not any(10.5 < s.start_s < 13.5 for s in out)   # the silent blank stretch: no invented text
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_transcribe.py -v -m "not slow"`
Expected: ImportError.

- [ ] **Step 3: Implement the module**

`to_sentences` ends a sentence at a word ending in `.`, `?` or `!`, and at the last word. It joins words with single spaces and trims the result. A sentence is unsure when its mean probability is below 0.5. `remove_repeats` compares lowercased text without punctuation, and when a run of 3 or more collapses, it keeps the first sentence's start and the last one's end. `transcribe` creates `WhisperModel(model_name, device="cpu", compute_type="int8")`, because CTranslate2 has no Mac graphics support. It runs `BatchedInferencePipeline(model).transcribe(str(wav), language="en", word_timestamps=True, vad_filter=True, batch_size=8)`. If that version also accepts `condition_on_previous_text`, pass `False`. Check `faster_whisper.available_models()` for the `"large-v3-turbo"` name; if it is missing, use `"mobiuslabsgmbh/faster-whisper-large-v3-turbo"`. Then apply `to_sentences` and `remove_repeats`. `transcribe_isolated` runs `transcribe` through `multiprocessing.get_context("spawn")` with a pool of one worker. Import `faster_whisper` only inside `transcribe`, so the main process never loads it.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_transcribe.py -v`
Expected: 6 passed. The first run downloads `tiny.en`, about 75 MB.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/transcribe.py tests/test_transcribe.py
git commit -m "Add step 2: speech to text with faster-whisper, sentences and repeat removal" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Step 4, linking sentences to slides

**Files:**
- Create: `src/slimstore/link.py`, `tests/test_link.py`

**Interfaces:**
- Consumes: `Sentence`, `SlideSpan`, `ScreenKind` and `LinkedSentence` (Task 3).
- Produces:
  - `link(sentences: list[Sentence], spans: list[SlideSpan]) -> list[LinkedSentence]`
  - `merge_adjacent(spans: list[SlideSpan]) -> list[SlideSpan]`

- [ ] **Step 1: Write the failing tests**

```python
S, SP = ScreenKind.SLIDE, ScreenKind.SPEAKER_ONLY

def test_a_sentence_goes_to_the_slide_it_overlaps_most():
    spans = [SlideSpan(1, S, 0, 10), SlideSpan(2, S, 10, 20)]
    assert link([Sentence(8.0, 13.0, "x")], spans)[0].slide_id == 2

def test_equal_overlap_goes_to_the_earlier_slide():
    spans = [SlideSpan(1, S, 0, 10), SlideSpan(2, S, 10, 20)]
    assert link([Sentence(9.0, 11.0, "x")], spans)[0].slide_id == 1

def test_speaker_only_and_no_pictures_give_no_slide():
    assert link([Sentence(1, 2, "x")], [SlideSpan(None, SP, 0, 10)])[0].slide_id is None
    assert link([Sentence(1, 2, "x")], [])[0].slide_id is None

def test_pieces_of_one_slide_are_joined_again():
    spans = [SlideSpan(3, S, 0, 120), SlideSpan(3, S, 120, 240), SlideSpan(4, S, 240, 250)]
    assert merge_adjacent(spans) == [SlideSpan(3, S, 0, 240), SlideSpan(4, S, 240, 250)]

def test_separate_showings_stay_separate():
    spans = [SlideSpan(3, S, 0, 10), SlideSpan(4, S, 10, 20), SlideSpan(3, S, 20, 30)]
    assert merge_adjacent(spans) == spans
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_link.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement both functions**

`link` only considers spans of kind `SLIDE`. `merge_adjacent` joins neighbours with the same `slide_id` and kind whose gap is at most 0.5 s.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_link.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/link.py tests/test_link.py
git commit -m "Add step 4: link each sentence to the slide on screen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 11: Step 5, the level A smaller version

**Files:**
- Create: `src/slimstore/package.py`, `tests/test_package.py`

**Interfaces:**
- Consumes: `Catalogue` and the model types (Task 3), `MediaInfo` (Task 2).
- Produces:
  - `PackageReport(package_dir: Path, before_bytes: int, after_bytes: int)` (frozen), with the property `saved_share: float` equal to `1 - after / before`
  - `build_level_a(catalogue: Catalogue, recording_id: int, info: MediaInfo, out_dir: Path) -> PackageReport`, which writes `out_dir/<recording stem>.slim/manifest.json` and copies the pictures of slides first seen in this recording into its `slides/` folder

Manifest keys (exact):

```json
{"level": "A",
 "source": {"name": "Kick off.mp4", "size_bytes": 0, "sha256": "", "duration_s": 0.0},
 "slides": [{"slide_id": 1, "pdf": {"path": "Roadmap.pdf", "page": 2}, "text": "", "spans": [[14.0, 24.0]]},
            {"slide_id": 7, "image": "slides/7.webp", "text": "", "spans": [[52.0, 60.0]]}],
 "speaker_only": [{"start": 0.0, "end": 10.0, "thumbnail": "thumbnails/7-0.webp"}],
 "sentences": [{"start": 15.0, "end": 18.0, "text": "", "slide_id": 1, "unsure": false, "speaker": null}]}
```

`"pdf"` is used for slides that have a page number, and `"image"` for slides with a saved picture. Slides are ordered by their first span. Thumbnails of speaker-only stretches are copied into the package's `thumbnails/` folder under their own file names.

- [ ] **Step 1: Write the failing tests**

```python
def test_manifest_points_to_pdf_pages_and_carries_new_pictures(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    pdf = cat.add_source("pdf", Path("Roadmap.pdf"), 1000, "p"); s1 = cat.add_slide(pdf, 1, "Launch plan", page_number=2)
    rec = cat.add_source("recording", Path("Kick off.mp4"), 1_000_000, "r")
    store = tmp_path / "store"; store.mkdir(); Image.new("RGB", (8, 8)).save(store / "x.webp", lossless=True)
    s2 = cat.add_slide(rec, 2, "Questions", image_path=store / "x.webp")
    Image.new("RGB", (8, 8)).save(store / "t.webp")
    cat.add_span(rec, SlideSpan(None, ScreenKind.SPEAKER_ONLY, 0, 10, thumbnail=store / "t.webp"))
    cat.add_span(rec, SlideSpan(s1, ScreenKind.SLIDE, 14, 24)); cat.add_span(rec, SlideSpan(s2, ScreenKind.SLIDE, 52, 60))
    cat.save_sentences(rec, [LinkedSentence(Sentence(15, 18, "The launch moves."), s1)])
    info = MediaInfo(Path("Kick off.mp4"), 60.0, 1_000_000, True, True, 0, "r")
    rep = build_level_a(cat, rec, info, tmp_path / "out")
    m = json.loads((rep.package_dir / "manifest.json").read_text())
    assert rep.package_dir.name == "Kick off.slim" and m["level"] == "A" and m["source"]["name"] == "Kick off.mp4"
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert by_id[s1]["pdf"] == {"path": "Roadmap.pdf", "page": 2} and "image" not in by_id[s1]
    assert by_id[s2]["image"] == f"slides/{s2}.webp" and (rep.package_dir / "slides" / f"{s2}.webp").exists()
    assert by_id[s1]["spans"] == [[14.0, 24.0]]
    assert m["speaker_only"] == [{"start": 0.0, "end": 10.0, "thumbnail": "thumbnails/t.webp"}]
    assert (rep.package_dir / "thumbnails" / "t.webp").exists()
    assert m["sentences"] == [{"start": 15.0, "end": 18.0, "text": "The launch moves.",
                               "slide_id": s1, "unsure": False, "speaker": None}]
    assert rep.before_bytes == 1_000_000
    assert rep.after_bytes == sum(f.stat().st_size for f in rep.package_dir.rglob("*") if f.is_file())

def test_saved_share():
    assert PackageReport(Path("x"), 1000, 20).saved_share == pytest.approx(0.98)
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_package.py -v`
Expected: ImportError.

- [ ] **Step 3: Implement `build_level_a`**

The PDF path in the manifest is the path stored for the slide's origin source. Write the manifest with `ensure_ascii=False` and an indent of 2. Building again replaces the package folder.

- [ ] **Step 4: Run the tests to see them pass**

Run: `uv run pytest tests/test_package.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/slimstore/package.py tests/test_package.py
git commit -m "Add step 5: build the level A smaller version and report the savings" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 12: The whole pipeline and the command line

**Files:**
- Create: `src/slimstore/pipeline.py`, `src/slimstore/cli.py`, `tests/test_pipeline.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `process_recording(recording: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path, model_name: str = "large-v3-turbo", force: bool = False, transcriber: Callable[[Path, str], list[Sentence]] = transcribe_isolated) -> PackageReport`, in `slimstore.pipeline`
  - `main(argv: list[str] | None = None) -> int`, in `slimstore.cli`

Order inside `process_recording`, with step names `"speech"`, `"slides"` and `"package"` stored through `mark_step_done`:
1. `probe_media`, which lets `UnreadableMediaError` through, then `add_source("recording", ...)`. With `force`, call `clear_recording_results` and `clear_steps`.
2. Speech, unless already done. With no sound, there are no sentences. Otherwise use an embedded subtitle track (`extract_subtitles`), or a `.vtt` or `.srt` file with the same name next to the recording, through `load_transcript`. Failing both, run `extract_audio` into `data_dir/work/<id>/sound.wav`, then the transcriber, then delete the WAV. Store the sentences as JSON in `data_dir/work/<id>/sentences.json`.
3. Slides, unless already done, and only when there are pictures: `area = find_slide_area(recording)`, then `split_long(find_stretches(recording, area=area, stats_csv=data_dir / "work" / str(id) / "changes.csv"))`, then `capture(..., area=area)`, then `classify` each picture. Blank pictures are skipped. Speaker-only pictures get `save_thumbnail(image, data_dir / "thumbnails" / f"{id}-{round(start_s * 1000)}.webp")` and become `SlideSpan(None, SPEAKER_ONLY, start, end, thumbnail=path)`. For each slide picture, read its text once with `ocr_text` to make a `SlideCandidate`, run `merge_builds` over the candidates, and send each one to `find_or_add_slide(catalogue, recording_id, image, text, slides_dir=data_dir / "slides")`. Finally `merge_adjacent` the spans and `add_span` each one.
4. Linking and packaging, unless already done: `link` the sentences to `spans_for`, then `save_sentences`, then `build_level_a`. When the package step was already done, still return a `PackageReport` read from the existing package folder.

CLI: `slimstore [--data DIR] pdf add PATH...` prints `Roadmap.pdf: 4 slides added` or `Roadmap (1).pdf: already in the catalogue`. `slimstore [--data DIR] process PATH [--out DIR] [--model NAME] [--force]` prints `Kick off.mp4: 1.2 MB before, 45.0 KB after, 96.3% saved`, then `Package: <folder>`, using sizes in powers of 1000 with one decimal. An unreadable file prints `cannot open: <path>: <reason>` to stderr and returns 2. `--data` defaults to `data`, and `--out` defaults to `<data>/out`.

- [ ] **Step 1: Write the failing tests**

```python
def fake_transcriber(wav, model_name):
    return [Sentence(15.0, 18.0, "The launch moves to the second quarter."), Sentence(53.0, 55.0, "Thank you, any questions?")]

def run(samples, tmp_path, recording, **kw):
    cat = Catalogue.open(tmp_path / "data" / "catalogue.db"); ids = add_pdf(cat, samples.pdf)
    rep = process_recording(recording, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                            transcriber=kw.pop("transcriber", fake_transcriber), **kw)
    return cat, ids, rep, json.loads((rep.package_dir / "manifest.json").read_text())

def test_sentences_are_linked_to_pdf_slides(samples, tmp_path):
    cat, ids, rep, m = run(samples, tmp_path, samples.video)
    by_id = {s["slide_id"]: s for s in m["slides"]}
    assert set(ids) <= set(by_id)
    assert [[round(a), round(b)] for a, b in by_id[ids[1]]["spans"]] == [[14, 24], [44, 52]]
    assert len([s for s in m["slides"] if "image" in s]) == 1
    assert m["sentences"][0]["slide_id"] == ids[1]
    assert rep.saved_share > 0.5

def test_processing_twice_changes_nothing(samples, tmp_path):   # Review Focus 1
    cat, ids, _, _ = run(samples, tmp_path, samples.video)
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    spans, sentences = cat.spans_for(rec), cat.sentences_for(rec)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      transcriber=lambda *a: pytest.fail("speech should not run again"))
    assert cat.spans_for(rec) == spans and cat.sentences_for(rec) == sentences
    assert cat.get_slide(ids[1]).use_count == 2

def test_force_runs_again_without_duplicates(samples, tmp_path):
    cat, ids, _, _ = run(samples, tmp_path, samples.video)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      transcriber=fake_transcriber, force=True)
    assert cat.get_slide(ids[1]).use_count == 2

def test_no_sound_gives_slides_only(samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(samples, tmp_path, samples.video_no_audio, transcriber=lambda *a: pytest.fail("no sound"))
    assert m["sentences"] == [] and m["slides"]

def test_no_pictures_gives_sentences_only(samples, tmp_path):   # Review Focus 4
    _, _, _, m = run(samples, tmp_path, samples.audio_only)
    assert m["slides"] == [] and len(m["sentences"]) == 2

def test_existing_subtitles_are_used(samples, tmp_path):
    _, _, _, m = run(samples, tmp_path, samples.subtitled, transcriber=lambda *a: pytest.fail("subtitles exist"))
    assert m["sentences"][0]["text"] == "The launch moves to the second quarter."

def test_a_meeting_layout_still_finds_the_pdf_slides(samples, tmp_path):
    _, ids, _, m = run(samples, tmp_path, samples.meeting)
    assert set(ids) <= {s["slide_id"] for s in m["slides"]}

def test_the_recording_is_never_changed(samples, tmp_path):
    before = hashlib.sha256(samples.video.read_bytes()).hexdigest()
    run(samples, tmp_path, samples.video)
    assert hashlib.sha256(samples.video.read_bytes()).hexdigest() == before

# tests/test_cli.py
def test_cannot_open(samples, tmp_path, capsys):
    assert main(["--data", str(tmp_path / "data"), "process", str(samples.broken)]) == 2
    assert "cannot open" in capsys.readouterr().err

def test_pdf_add_reports_copies(samples, tmp_path, capsys):
    main(["--data", str(tmp_path / "data"), "pdf", "add", str(samples.pdf), str(samples.pdf_copy)])
    out = capsys.readouterr().out
    assert "Roadmap.pdf: 4 slides added" in out and "Roadmap (1).pdf: already in the catalogue" in out

@pytest.mark.slow
def test_process_end_to_end(samples, tmp_path, capsys):
    data = str(tmp_path / "data")
    main(["--data", data, "pdf", "add", str(samples.pdf)])
    assert main(["--data", data, "process", str(samples.video), "--model", "tiny.en"]) == 0
    out = capsys.readouterr().out
    assert "Kick off.mp4:" in out and "saved" in out and "Kick off.slim" in out
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_pipeline.py tests/test_cli.py -v -m "not slow"`
Expected: ImportError.

- [ ] **Step 3: Implement `process_recording` and `main`**

Follow the order above. Keep `pipeline.py` free of picture logic, so it only calls the step modules.

- [ ] **Step 4: Run the whole suite, including the slow tests**

Run: `uv run pytest -v`
Expected: every test passes.

- [ ] **Step 5: Try it by hand on the sample**

Run, with the samples folder pytest printed or a fresh one from `make_samples`:
`uv run slimstore --data /tmp/slim pdf add "<samples>/Roadmap.pdf" && uv run slimstore --data /tmp/slim process "<samples>/Kick off.mp4" --model tiny.en`
Expected: a savings line, and a `Kick off.slim` folder whose `manifest.json` lists 5 slides (4 PDF pointers and 1 picture).

- [ ] **Step 6: Commit**

```bash
git add src/slimstore/pipeline.py src/slimstore/cli.py tests/test_pipeline.py tests/test_cli.py
git commit -m "Add the processing pipeline and the slimstore command" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```
