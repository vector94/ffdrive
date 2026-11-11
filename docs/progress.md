# What we have done so far

*Last updated: 11 November 2026*

This document sums up where Slimstore stands two days before the hackathon. It covers the documents we wrote, the first piece of working code, how we checked it, and what comes next. The [overview](overview.md) explains the plan; this document explains what exists today.

## In short

- **The plan is written.** It has 4 stakeholders, 12 use cases, 56 functional and 25 non-functional requirements, a design, research on current tools, and diagrams.
- **The first piece of the app works.** The `slimstore` command turns one recording of a talk into a small package of text and slides (level A). Each spoken sentence is linked to the slide that was on screen. A slide that is already in a PDF is stored as a pointer to that page, not as a picture.
- **Example.** On our 60-second test recording, the package keeps all 5 slides and all 6 spoken sentences in 9.9 KB. The recording itself is 231.8 KB.
- **It is checked.** There are 114 automated tests. An independent review of all the code found 3 critical and 8 important problems, and all of them are fixed.
- **It has not seen a real Ericsson recording yet.** Running it on their sample files is the first thing to do at kickoff.
- **The code is on the branch `process-one-recording`** (21 commits). It is not merged into `main` yet.
- **Since then: a simple check app** (branch `base-app`). `uv run slimstore app` opens a local page where you can:
  - add a folder or upload files;
  - follow each file's progress bar;
  - read a recording in time order;
  - delete results.

  The first real test was a 20-minute class lecture, recorded in PowerPoint's editing view with webcams. It got the transcript, the slide order and the linking right, but its pictures showed the whole screen. Fixed since:
  - **The slide is found by its frame.** The app takes the smallest slide-shaped rectangle that is on screen all the time and holds the slide's changes.
  - **Text recognition keeps only the words it is confident about.** Drawings no longer add junk words.
  - **Slides match more reliably.** A number that text recognition missed is no longer a conflict, and two nearly identical pictures count as one slide.

  The lecture now gives its 8 real slides, each picture showing just the slide, in 346 KB instead of 114.8 MB.

## Timeline

| When | What we did | Where it is |
|------------|--------------------------------------------------|----------------------------------|
| 10 Nov | Read Ericsson's brief. Agreed the stakeholders, use cases and requirements. | `requirements.md` |
| 10–11 Nov | Drew the design and wrote the technical choices. Researched the current tools. | `requirements.md`, `research-notes.md`, `design.png` |
| 11 Nov | Worked out how one recording is processed, step by step, with three detail diagrams. Applied three outside reviews of the design. | `requirements.md` ("Video processing"), `video-processing*.png` |
| 11 Nov | Wrote a 12-task build plan and built it, writing each test before its code. | `docs/superpowers/plans/`, `src/`, `tests/` |
| 11 Nov | Had all the code reviewed independently, and fixed everything that could lose or mix up slides. | the same branch |

## The documents

| Document | What is in it |
|------------------------|------------------------------------------------------------|
| `requirements.md` | The main document: stakeholders, use cases, requirements, the design, technical choices and how one recording is processed, with examples |
| `overview.md` | The short version of the plan, and the build order |
| `research-notes.md` | Every tool and method we compared, with sources |
| `design.png`, `video-processing*.png` | How the app works inside, how one recording is processed, and the details of steps 1 to 3 |
| `superpowers/plans/2026-11-11-process-one-recording.md` | The build plan for the first piece of code |
| `progress.md` | This document |

## The first working piece: processing one recording

You give it two things: a recording of a talk (for example an MP4) and the PDFs of the slides that were shown. It gives back a folder named after the recording, for example `Kick off.slim`, which holds:

- what was said, as sentences with start and end times;
- every slide that was shown, as a pointer to a PDF page or, when no PDF has it, as one lossless picture;
- when each slide was on screen;
- which slide was on screen for each sentence.

The original recording is never changed.

### The five steps, as built

| Step | What happens | Tools |
|-------------------|------------------------------------------------------------|----------------------|
| 1. Check the file | Reads the length and the streams, and takes a SHA-256 fingerprint of the whole file. Takes out the sound as a 16 kHz WAV. | ffprobe, ffmpeg |
| 2. Speech to text | Uses subtitles if the file has them, or a `.vtt` or `.srt` file next to it. Otherwise runs Whisper large-v3-turbo. Gives sentences with times, and collapses a sentence repeated three or more times in a row (a known Whisper mistake). | faster-whisper, on the CPU, in its own process |
| 3. Slides | Finds the part of the picture where the slides are, ignoring a webcam. Finds the stretches where the slide stays the same for at least 3 seconds, and takes one picture of each. Drops blank screens, cuts off black borders and marks stretches that show only a speaker. Reads the text on each slide, joins build steps (bullets appearing one by one), then looks for the same slide in the catalogue. | OpenCV, PySceneDetect with our own change test, Tesseract, imagehash |
| 4. Link | Gives each sentence the slide it overlaps most in time. | none needed |
| 5. Package (level A) | Writes `manifest.json` with the new slide pictures and speaker thumbnails, and reports the size before and after. | Pillow (WebP) |

Everything the app learns goes into the **catalogue**, one SQLite file in the data folder. Each step is recorded when it finishes, so running the command again skips the finished steps. `--force` starts over.

### A worked example

`Kick off.mp4` is the main test recording. Our tests generate it, so we know exactly what is in it:

| Time | On screen | What is said |
|-----------|----------------------------------------------------|------------------------------------------|
| 0–10 s | Roadmap.pdf page 1, "Kickoff" | "Welcome everyone to the project kickoff." |
| 10–14 s | A black screen with "Connecting..." | nothing |
| 14–24 s | Page 2, "Launch plan" | "The launch moves to the second quarter." |
| 24–34 s | Page 3: "Quarter 1 budget is 120 thousand euro" | "For quarter one the budget is…" |
| 34–44 s | Page 4: the same layout, "Quarter 2 budget is 150 thousand euro" | "For quarter two the budget grows…" |
| 44–52 s | Page 2 again | "Let us go back to the launch plan for a moment." |
| 52–60 s | "Questions", a slide that is in no PDF | "Thank you, any questions?" |

Two commands:

```
slimstore pdf add Roadmap.pdf
  Roadmap.pdf: 4 slides added
slimstore process "Kick off.mp4"
  Kick off.mp4: 231.8 KB before, 9.9 KB after, 95.7% saved
```

What happened:

- The black screen was dropped.
- Pages 1 to 4 were recognised as pages of Roadmap.pdf, so the package stores pointers to them, not pictures. Page 2 gets two time spans, 14–24 s and 44–52 s.
- Pages 3 and 4 look almost the same: their picture fingerprints differ in only 0 to 2 of 64 bits. But their numbers differ (120 and 150), so they stay two separate slides.
- "Questions" is in no PDF, so it is kept once, as a 6.9 KB lossless WebP picture.
- Each sentence points to its slide. For example, "The launch moves to the second quarter." points to page 2.

Part of the `manifest.json` it wrote:

```json
{
  "level": "A",
  "source": {"name": "Kick off.mp4", "size_bytes": 231841, "sha256": "7377453a5845…", "duration_s": 60.02},
  "slides": [
    {"slide_id": 2, "pdf": {"path": ".../Roadmap.pdf", "page": 2},
     "text": "Launch plan The launch moves to the second quarter",
     "spans": [[14.0, 24.0], [44.0, 52.0]]},
    {"slide_id": 5, "image": "slides/5.webp",
     "text": "Questions Thank you for listening", "spans": [[52.0, 60.0]]}
  ],
  "sentences": [
    {"start": 14.3, "end": 15.98, "text": "The launch moves to the second quarter.",
     "slide_id": 2, "unsure": false, "speaker": null}
  ]
}
```

### Results on our test recordings

These runs used the small `tiny.en` speech model.

| Recording | What it tests | Before | After | Saved | Slides kept |
|-----------------------|---------------------------------------------|----------|---------|--------|----------------------------------|
| `Kick off.mp4` | The talk above | 231.8 KB | 9.9 KB | 95.7% | 4 PDF pages + 1 picture, all 6 sentences linked |
| `meeting.mp4` | The same talk inside a meeting layout with a toolbar and a moving webcam | 247.3 KB | 9.9 KB | 96.0% | 4 PDF pages + 1 picture, all 6 sentences linked |
| `no blank.mp4` | Slides with no blank screen in between | 92.6 KB | 1.7 KB | 98.1% | All 4 PDF pages |
| `faded.mp4` | 0.7-second fades between slides | 171.6 KB | 1.7 KB | 99.0% | All 4 PDF pages |
| `clicked past.mp4` | A slide clicked past in 1.5 seconds | 57.4 KB | 971 B | 98.3% | Pages 1 and 3. The 1.5-second slide is skipped by design, because a stretch must last 3 seconds. |
| `changes only.mp4` | One frame per slide, as some screen recorders write | 29.3 KB | 8.8 KB | 69.8% | 4 PDF pages + 1 picture |

These recordings are a minute or less and very simple, so the percentages say little about real savings. The last one saves less only because the file itself is tiny. Ericsson's own example is a 2-hour, 1 GB recording that becomes about 2 MB, and we must measure that on their files.

### Try it

```bash
brew install ffmpeg tesseract   # once
uv sync
uv run pytest -m "not slow"     # the quick tests; the first run also makes the sample files
S=.pytest_cache/d/slimstore-samples-v2
uv run slimstore --data /tmp/slim pdf add "$S/Roadmap.pdf"
uv run slimstore --data /tmp/slim process "$S/Kick off.mp4" --model tiny.en
open "/tmp/slim/out/Kick off.slim"
```

`--model tiny.en` is a small, fast speech model for trying things out. Without it, the first run downloads Whisper large-v3-turbo, about 1.6 GB.

## How we checked it

- **Tests first.** Every piece was written test first: 114 automated tests. 112 of them are quick; the other 2 run Whisper.
- **Test recordings with known answers.** The tests make their own sample files, so the time of every slide is known exactly:
  - the talk above, and the same talk in a meeting layout with a moving webcam;
  - versions without sound, with sound only, with a subtitle track, and a broken file;
  - a renamed copy of the PDF, and a password-protected PDF;
  - a deck with no blank screen, and one with 0.7-second fades;
  - a slide clicked past in 1.5 seconds, and a last slide shown for only 2 seconds;
  - a recording that stores one frame per slide.
- **An independent review.** A second AI agent, which had not written the code, reviewed all of it against the plan and ran its own experiments. It found 3 critical and 8 important problems. Every one of them is fixed, each with a test that failed before the fix:

| Problem found | What happens now |
|------------------------------------------------------------|------------------------------------------------|
| A slide shown for less than 3 seconds replaced the picture of the slide before it, so that slide was lost. | The picture comes from the slide's own stretch. |
| Without a blank screen in the recording, the slide area missed every title, so no PDF page matched. | The slide area covers all the text that changes. |
| The same file reached by another path was processed again. Two different files named `talk.mp4` overwrote one package. | A recording is known by its content, and each recording gets its own package (`talk.slim` and `talk 6cec0259.slim`). |
| Fades between slides were taken for live video, which hid the row with the numbers. | Only changes that keep changing count as live video. |
| A run stopped halfway could save the time spans twice, or leave a slide without its picture. | The spans are saved all at once, and a missing picture is written the next time the slide is found. |
| A password-protected PDF, or one that failed partway, stayed in the catalogue with missing slides. | A PDF goes in with all its pages or not at all. A locked one gives "cannot open: password-protected". |
| "Q1 … 120k" and "Q2 … 150k" counted as the same slide, and title-only slides with the same layout were merged. | Numbers such as Q1, 120k and FY2025 must match exactly, and short titles must match. |
| A chart was folded into the next slide when that slide repeated its title. | Two slides are joined as build steps only when the later picture still shows everything the earlier one showed. |
| If the speech process crashed, the command waited forever. | It stops with an error. |
| Memory grew with the length of the recording. | Pictures go through one at a time. |
| Screen recorders that store a frame only when the screen changes gave one stretch for the whole talk. | Every slide is found. |

## Decisions we made while building

| Decision | Why |
|----------------------------------------------------------|------------------------------------------------------------|
| English only for now. | Agreed on 11 November. Swedish comes later. |
| Speech to text runs in its own process. | OpenCV and faster-whisper each bring their own copy of ffmpeg's libraries, and two copies in one process can clash. |
| Our own slide-change test runs inside PySceneDetect. | Its built-in detectors average over the whole picture, so they miss one changed number on a white slide. |
| The slide area is found for each recording. | The slide may be letterboxed or shown inside a meeting layout. A webcam is left out because it keeps changing. |
| Each picture is taken shortly before its slide was last seen, using ffmpeg's exact seeking. | Taking it near the end of the stretch could catch the next slide, or a slide shown only briefly. PySceneDetect's own seeking lands on the wrong picture in recordings that store a frame only on change. |
| A screen counts as blank only when 99.9% of it is even. | A title slide with two short lines differs in only about 1% of its pixels. A black screen with "Connecting..." differs in 0.03%. |
| Two slides are the same only if their words agree, with numbers matching exactly. | Slides made from one template look almost the same, but different numbers mean different content. |
| Bullets that appear one by one are joined into the complete slide, but only when the later picture still shows everything the earlier one did. | This saves pictures without losing a chart. |
| PDF slides are stored as pointers (file and page). New slides are stored as lossless WebP, and each package carries every picture it shows. | The PDF stays, so there is no need for a second copy. An earlier recording may be deleted by clean-up, so its pictures cannot live only there. |
| The same content is never processed twice. | Each file is identified by its SHA-256 fingerprint, whatever it is called. |
| Whisper runs on the CPU (int8). | CTranslate2 had no Apple GPU support when we chose it. Version 4.9 now offers an experimental Apple GPU (MPS) mode said to be twice as fast, which is worth measuring. |

## Surprises worth knowing

- **OpenCV 5.0 removed the Haar face detector**, so we pinned OpenCV below 5.
- **faster-whisper 1.2.1 cannot decode files with PyAV 19.** We hand it the sound samples ourselves, which avoids the problem.
- **Importing PySceneDetect loads PyAV**, a second copy of ffmpeg's libraries next to OpenCV's. We hide PyAV while PySceneDetect loads.
- **Random noise is no stand-in for a webcam.** The video encoder turns it into an almost still picture that changes only now and then, so our test webcam is a moving square.
- **The draft rule for very short slide texts was wrong.** It said that with fewer than 3 words the text check gives no answer, and that merged title slides such as "Agenda" and "Summary". Now short texts with different words are different slides.

## What it does not do yet

- **No real recording yet.** It has not run on a real recording. Speed, accuracy and real savings are still unknown; every number above comes from generated samples.
- **Only level A.** Levels B (adding the compressed sound) and C (a smaller video) are not built.
- **Only processing.** There is no scanner, no duplicate finder for whole files, no clean-up, no search, no viewer and no web screens yet. These come next in the build order.
- **One slide area per recording.** A recording that switches layout partway, for example from full-screen sharing to gallery view, is cut with one box.
- **Unchanging bands in a slide template.** A solid band or a large logo that never changes may stop the slide area short. Such slides are then stored as pictures instead of being matched to their PDF pages, so nothing is lost, but nothing is saved either.
- **Accents and PDF ligatures** (such as "ﬁ") are not handled yet.
- **Small known issues:**
  - transcripts show "120 ,000" instead of "120,000";
  - `--force` leaves old slide pictures behind in the data folder;
  - a stretch whose picture cannot be read is skipped without a warning;
  - subtitles stored as pictures (PGS or DVD) would stop the run;
  - the manifest does not record where the original file was or its date yet (requirement 7.4);
  - after an interruption, speech to text starts again from the beginning;
  - the README still says there is no code.
- **The sample files need macOS**, because they are made with the `say` command. So the tests that use them run only on a Mac.

## Needs the team's decision

1. **The rule for short slide texts.** The main document still states the draft rule from "Surprises worth knowing". Should we change its wording to the new rule?
2. **Should a level A package stand on its own?** Today it carries every picture it shows, even pictures that an earlier recording showed first. That makes it a few tens of KB bigger for each shared slide.
3. **What to do with the branch:** merge `process-one-recording` into `main`, push it and open a pull request, or keep it as it is.
4. **The kickoff questions in the overview still stand.** The most important is whether the sample files may leave our laptops.

## Next steps

1. Decide on the branch (decision 3).
2. At kickoff, get Ericsson's sample files and run the tool on them. Measure the speed (CPU and Apple GPU), how accurate the text is, and how much is saved.
3. Tune the starting values on those recordings: the change test, the blank-screen rule, the slide area and the speaker-only rule.
4. Continue with the build order in the overview: scan, duplicates and savings first, then documents, search, levels B and C, the viewer and clean-up.

## Where things are

| Path | What it is |
|-----------------------------------|----------------------------------------------------------------|
| `docs/` | All documents and diagrams |
| `src/slimstore/cli.py` | The `slimstore` command: `pdf add` and `process` |
| `src/slimstore/pipeline.py` | Runs the five steps in order and skips the finished ones |
| `src/slimstore/probe.py` | Step 1: checks the file and takes out the sound |
| `src/slimstore/transcribe.py` | Step 2: speech to text, subtitles and sentences |
| `src/slimstore/area.py` | Step 3: finds the slide area and the live video to ignore |
| `src/slimstore/stretches.py` | Step 3: finds where the slide stays the same and takes one picture per stretch |
| `src/slimstore/screen.py` | Step 3: blank screens, black borders, speaker-only stretches |
| `src/slimstore/text.py`, `match.py` | Step 3: reads slide text, joins build steps, finds the same slide in the catalogue |
| `src/slimstore/pdfs.py` | Adds PDFs to the catalogue, one slide per page |
| `src/slimstore/link.py` | Step 4: links sentences to slides |
| `src/slimstore/package.py` | Step 5: builds the level A package and reports the savings |
| `src/slimstore/catalogue.py` | The catalogue (SQLite) |
| `tests/` | 114 tests, and `samples.py`, which makes the sample files with known slide times |

The code is 1,536 lines in 17 files, with 1,203 lines of tests. It runs on one laptop: an M4 Pro with 24 GB of memory, Python 3.12, ffmpeg 9 and Tesseract 5.5.
