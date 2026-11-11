# Slimstore check app: design

*11 November 2026. Cut down on request to only what is needed to check that the current parsing works.*

## Why

To see whether the parsing works on real recordings, starting with a 20-minute class lecture. It is also the first piece of the app, to be extended later.

## What it does

1. **Start:** `uv run slimstore app` starts the app on `127.0.0.1` and opens the browser.
2. **Add:** paste a folder or file path, or upload files. Processing starts right away: PDFs first, so recordings can match their pages, then recordings, one file at a time.
3. **Progress:** each file shows one of these:
   - waiting;
   - its current step: check, speech, slides, link or package;
   - done, with size before → after;
   - failed, with the reason.
4. **Library:** every processed file, newest first, with Open and Delete.
5. **Document:**
   - **A recording** is shown as sections in time order. Each section has its time span, the slide picture, where the slide came from (a PDF page, a new picture, or speaker only), and the sentences said during it. A slide shown twice appears at both times.
   - **A PDF** is shown as its pages in order, with their text.
6. **Delete:**
   - It removes Slimstore's results for the file: its catalogue entries, package, stored pictures and work folder.
   - It never removes the video or PDF itself.
   - A PDF whose pages a recording uses cannot be deleted until that recording is deleted.

## How

- **Server:** FastAPI with a JSON API and one plain HTML page. There is no build step.
- **Processing:** one background thread works through the queue, which lives in memory.
- **Catalogue:** switches to WAL mode, so the page can read while processing writes.
- **Offline:** nothing is loaded from the internet.

## Not now

- React;
- the check details: dropped blank screens, match distances, the slide-area frame;
- a video player;
- "process again";
- keeping the queue across restarts;
- search, savings and clean-up.
