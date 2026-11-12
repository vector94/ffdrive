# Slimstore

Slimstore frees up storage without losing information, and makes the content searchable and usable by AI.

It turns long recordings into text and slides, finds duplicate files and repeated slides, and keeps everything searchable after the originals are removed. It is designed for any organisation. Its first use is Ericsson's Data Storage Optimization challenge at the Campor × BUILD Hackathon, 13 to 15 November 2026.

Slimstore is a working name.

## Status

These parts work:

- **Processing a recording** into a small package of text and slides: speech to text, slide detection, matching to PDF pages and deck slides, linking each sentence to its slide, and the size before and after. The package holds `content.md` to read it in order and `transcript.vtt` to play it alongside; level B also keeps the speech as sound. A processing log records why each step decided what it did. A slide whose text leaves out much of what is drawn is flagged, and so is a recording that is mostly continuous motion, such as a screen demo.
- **PDFs and PowerPoint decks**: each page or slide with its text, and a deck's speaker notes. Each PDF gets a smaller copy that loses nothing, checked page by page, and kept only when it is smaller.
- **Versions**: revisions of one document are linked by their document number or their name, such as Rev B and Rev C, and two versions compare slide by slide: what stayed, what changed (a changed number stands out), what was added and what was removed.
- **Scanning storage**: folders become places, exact duplicates are found across them, and the savings before and after are counted, with Slimstore's own data included. Each file's date says where it came from: inside the file, its name, or when it was last changed.
- **The app**: the Library (add files, follow them, open or delete each), a viewer that reads a recording in time order with Watch mode (the slides follow the sound), a Related tab and a Check tab showing that log, a viewer for PDFs and decks that compares versions, and Storage (scan, places, duplicates, savings).

See [What we have done so far](docs/progress.md).

Not built yet: search and ask, the knowledge graph, clean-up and the bin, and level C.

## Run the app

You need macOS, [uv](https://docs.astral.sh/uv/), ffmpeg and Tesseract.

```bash
brew install uv ffmpeg tesseract   # once
uv sync                            # installs Python 3.12 and the packages
uv run slimstore app               # opens http://127.0.0.1:8000 in your browser
```

Two more tools help, and Slimstore works without them: `brew install --cask libreoffice` draws PowerPoint slides as the deck shows them (without it, each slide is drawn from its text), and `brew install qpdf` writes the smaller PDF copies (without it, PyMuPDF does).

1. In **Library**, add a file or a folder by its path, or upload files. PDFs and PowerPoint decks are processed first, so recordings can match their pages and slides. Tick **Also keep the speech as sound** to play recordings in Watch mode; it adds about 9 MB an hour.
2. Each file shows its steps, a bar and the time taken, and joins the list of files when it's done.
3. **Open** a recording to read it in time order: the slides on the left, the selected slide large, and on the right what was said, a **Related** tab (where the file is stored, and the decks it shows) and a **Check** tab that says why each step decided what it did. With its speech kept as sound, press play and the slides follow. **Delete** removes Slimstore's results, never the file itself.
4. **Open** a PDF or a deck to read its pages, with a deck's speaker notes. **Related** lists its other versions and the recordings that show it; **Compare versions** puts two versions side by side, slide by slide.
5. In **Storage**, scan a folder as a place: what it holds, the identical files across places, and how much clean-up would save. Scanning only reads files.

The first recording downloads the speech-to-text model, about 1.6 GB. For a quick try, use the small model: `uv run slimstore app --model tiny.en`. Everything stays on your laptop. The app only listens on `127.0.0.1`, and results go into `data/`, which git ignores. Stop the app with Ctrl+C.

There is also a command line: `uv run slimstore pdf add Roadmap.pdf`, `uv run slimstore pptx add "Radio review.pptx"` and `uv run slimstore process --level B "Kick off.mp4"`.

## Documents

- [What we have done so far](docs/progress.md): where things stand.
- [Overview](docs/overview.md): the short version of the plan. Start here.
- [Requirements](docs/requirements.md): stakeholders, use cases, requirements, design and technical choices, with examples.
- [Research notes](docs/research-notes.md): the tools and methods we compared, with sources.

The diagrams are drawn with PlantUML. To redraw one after changing its `.puml` file, run `plantuml -tpng docs/design.puml`.

## Development

```bash
docker compose up -d --wait postgres   # the catalogue's database, on 127.0.0.1:5433
uv run pytest -m "not slow"     # the quick tests, about two minutes
uv run pytest                   # everything; downloads a small speech-to-text model the first time
```

The tests make their own sample files with known slide timings (`tests/samples.py`) and keep them in pytest's cache folder between runs.

## Changing the UI

The app's page is a React app in `ui/`. Its build is committed in `src/slimstore/web/ui_build/`, so running the app needs no Node; changing the page does.

1. Install Node 20.19 or newer: `brew install node`.
2. Install the page's packages: `npm --prefix ui ci`.
3. While working, run `npm --prefix ui run dev` next to `uv run slimstore app`. The page is then at http://127.0.0.1:5173, and it passes its calls to the API on to the app. Its tests run with `npm --prefix ui test -- --run`.
4. Before committing, run `npm --prefix ui run build`. The Python tests fail when the committed build is older than `ui/`.

After changing what the API replies, regenerate the page's types: `uv run python -m slimstore.web.openapi > ui/openapi.json`, then `npm --prefix ui run types`.

## Sample files

Put Ericsson's sample files in a folder named `data/`. Git ignores that folder, so the files are never uploaded.
