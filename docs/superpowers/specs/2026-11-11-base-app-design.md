# Slimstore base app: design

*11 November 2026. Status: waiting for approval.*

## Why

1. **To see whether the parsing works.** So far the engine has only been checked by tests on generated samples. We need to look at what it made from a real recording, next to the recording itself. The first real example is a 20-minute class lecture (a screen recording of PowerPoint's editing view, with webcams on the right). At kickoff, the next examples are Ericsson's files.
2. **To start the app the hackathon needs.** This is the base that later screens get added to: search, savings, clean-up.

## What a person does

1. Runs `uv run slimstore app`. The browser opens at `http://127.0.0.1:8000`.
2. Adds files, either by pasting a folder path or by uploading files.
3. Watches each file's progress.
4. Opens a processed file and reads it as a document in proper order: the slides in the order they were shown, with what was said under each. A **Check** switch shows how the file was parsed.
5. Deletes a processed file's result, to redo it after a fix or to tidy the library. The file itself is never touched.

## What the base app does

### 1. Add files
- **Folder:** paste a path and press "Find files". The app looks through the folder and its subfolders and lists every file with its type and size.
  - PDFs and recordings will be processed.
  - Everything else is listed as "not processed yet".
  - Nothing starts until the person presses "Process N files". *(my call: a big folder is never processed by mistake)*
- **Upload:** pick or drop files. They are copied into `data/uploads/`, then processed like the rest.
- **Recordings** are video or sound files: `.mp4 .mov .m4v .mkv .webm .avi .wmv .m4a .mp3 .wav .aac .ogg .flac`. ffprobe has the final word: a file it cannot read fails with "cannot open: …".
- **Duplicates:** a file whose content is already in the catalogue, under any name, is shown as "already processed" and not processed again. The engine already does this by SHA-256.

### 2. Progress
- **Order:** one file at a time. PDFs go first, so recordings can match their pages; recordings follow in the order they were found.
- **Status:** each file shows one of these:
  - waiting;
  - working, with the current step and a progress bar;
  - done, with size before → after and % saved;
  - failed, with the reason.
- **Steps for a recording:** Check, Speech, Slides, Link, Package. A PDF has one step: Pages (n of N).
- **It survives a page reload,** because the queue lives in the catalogue, not in the browser.
- **If the app is stopped partway,** the next start carries on with the waiting files and redoes the interrupted one. The engine already skips finished steps.

### 3. Library (the home screen)
- **Contents:** every processed file, newest first *(my call)*. Each row shows the name, the type and when it was processed.
  - **A recording** also shows its length, size before → after and % saved.
  - **A PDF** also shows its number of pages and its size. PDFs are kept as they are, so they have no "after".
- **Files processed earlier from the command line** appear here too. The catalogue is the list, not the job queue. *(my call)*
- **Actions:**
  - **Open** and **Delete**, for every file.
  - **Process again**, for recordings only (the engine's `--force`). A PDF is deleted and added again instead. *(my call)*
- **Progress panel:** shown at the top while anything is waiting or working.

### 4. Document view: a recording

```
┌ Lecture 2.mp4 · 19:34 · 109.5 MB → 2.1 MB · 98% saved · transcript: Whisper large-v3-turbo ─ [Check ○] ┐
│                                                         │                                        │
│ 00:00–01:12  Slide · new picture                        │   ┌──────────────────────────────┐     │
│ [slide picture]                                         │   │   video player (the original) │     │
│ 00:03  Good morning, today we continue with Ethernet.   │   │   jumps to a section's time   │     │
│ 00:41  …                                                │   │   when you click it           │     │
│                                                         │   └──────────────────────────────┘     │
│ 01:12–03:40  Slide · Lecture 2.pdf, page 2              │                                        │
│ [slide picture]                                         │                                        │
│ 01:15  The outline: Ethernet, switching, …              │                                        │
└─────────────────────────────────────────────────────────┴────────────────────────────────────────┘
```

- **Sections in time order.** There is one section for each time span when the same thing was on screen:
  - **a slide:** its picture (the PDF page or the stored picture), its time span, where it came from ("Lecture 2.pdf, page 2" or "new picture"), and every sentence said during that span, each with its time;
  - **a speaker-only part:** its thumbnail and the sentences said during it.
- **Placement.** A slide shown twice appears at both times. A sentence linked to no slide appears in its place in time. A recording with no pictures shows only the sentences.
- **Video player** *(my call)*. It plays the original file from where it is, and clicking a section jumps to its start. This makes checking against the video quick. If the file is gone or the browser cannot play it (MKV, AVI), the document shows without the player.
- **The Check switch** adds how the file was parsed:
  - **At the top:** one frame from the recording with the detected slide area drawn on it and the ignored live video (webcams) shaded.
  - **In each slide section:** the picture taken from the recording next to what it matched, with the fingerprint distance and whether the words agreed, or "not found in the catalogue".
  - **In their place in time:** the stretches that were dropped as blank screens and the build steps that were joined into a slide, each with its picture.
  - **For a file processed before the app existed** (it has no trace), the Check view says so and offers "Process again". *(my call)*

### 5. Document view: a PDF
- Each page in order: its picture and its text.
- **"Shown in"** under each page: the recordings and times where it appeared. Clicking one opens that recording's document at that time.

### 6. Delete
- **Removes Slimstore's result for the file:**
  - its catalogue entries (time spans, sentences, steps, and slides first seen in it);
  - its package folder;
  - its stored slide pictures and thumbnails;
  - its work folder.
- **Never deletes or changes any video or PDF file.** That includes the original and the uploaded copy in `data/uploads/`. *(my call: Slimstore's rule that nothing is lost; uploaded copies can be removed by hand)*
- **Slides another file still uses are kept,** and they pass to that file.
- **A PDF cannot be deleted while a processed recording points to its pages.** The app lists those recordings. *(my call: no broken pointers)*
- **It asks first:** "Delete Slimstore's result for Lecture 2.mp4? The file itself stays."

## Not in the base app

- search and ask;
- scanning storage for duplicates and savings scenarios;
- clean-up of original files;
- levels B and C;
- user accounts, running on a server for several people, Docker, a desktop window;
- stopping a file midway, and editing results by hand;
- Swedish.

## Would make it a failure even if it works

- Changing, moving or deleting any original or uploaded file.
- Anything leaving the laptop. The server listens on `127.0.0.1` only, and the page loads nothing from the internet: no font or script CDNs.
- A page that freezes while files are processed, or loses progress or results on a reload.
- A view that hides parsing mistakes. With Check on, everything the parser dropped or joined must be visible.

## Constraints

- **Builds on the existing engine** in `src/slimstore/` (catalogue, `process_recording`, `add_pdf`). `slimstore pdf add` and `slimstore process` keep working.
- **Back end:** Python 3.12, FastAPI and uvicorn.
- **Front end:** React with TypeScript, built with Vite (Node 24 is installed) into static files that FastAPI serves.
- **Starting it:** one command, `uv run slimstore app [--data DIR] [--port 8000] [--model NAME]`. It opens the browser. The speech model is chosen here and defaults to `large-v3-turbo`.
- **Platform:** a macOS laptop for now. It must work in Chrome, Safari and Firefox.
- **Language:** English only.

## How it works (decided)

- **One process.** One FastAPI process serves the API under `/api` and the built React app at `/`.
- **A background worker.** One worker thread processes the queue. Whisper still runs in its own process, as it does now.
- **A jobs table in the catalogue.** It holds the file, its kind, status, current step, fraction done, message and times. Each thread opens its own SQLite connection, and the catalogue switches to WAL mode so the page can read while the worker writes.
- **Progress from the engine.** It reports progress through a callback: the step name and a fraction from 0 to 1.
  - **Speech:** the end time of the last transcribed segment divided by the length. The speech process sends this back.
  - **Slides:** the position in the video while stretches are found, then pictures done out of the total.
- **Polling.** The page asks `/api/jobs` once a second while anything is waiting or working.
- **A trace for the Check view.** Processing writes, per stretch: the times, the kind, a small picture, the text read, and the match decision (candidate, fingerprint distance, words verdict, or "joined into"). It also saves the slide-area frame. All of this goes in the recording's work folder, not in the package.
- **Video playback.** The original file is streamed from its own location through the API, with range requests so the player can jump. Only files the catalogue knows can be streamed; the API never serves an arbitrary path. *(my call)*

## Left to the builder

- the API's paths and shapes, and the React component structure;
- the styling: plain and readable;
- polling or server-sent events;
- the trace's file format;
- how the front-end build is wired into `slimstore app`;
- what happens if the port is taken;
- tests: API tests with FastAPI's test client on the generated samples, plus a smoke test of the built page. Front-end unit tests can be few.
