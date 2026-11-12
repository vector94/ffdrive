# Slimstore

Slimstore frees up storage without losing information, and makes the content searchable and usable by AI.

It turns long recordings into text and slides, finds duplicate files and repeated slides, and keeps everything searchable after the originals are removed. It is designed for any organisation. Its first use is Ericsson's Data Storage Optimization challenge at the Campor × BUILD Hackathon, 13 to 15 November 2026.

Slimstore is a working name.

## Status

The first piece works: processing one recording into a small package of text and slides, with speech to text, slide detection, matching to PDF pages, linking each sentence to its slide, and the size before and after. A simple local app shows the results so we can check them. See [What we have done so far](docs/progress.md).

Not built yet: scanning storage for duplicates, search, clean-up, and levels B and C.

## Run the app

You need macOS, [uv](https://docs.astral.sh/uv/), ffmpeg and Tesseract.

```bash
brew install uv ffmpeg tesseract   # once
uv sync                            # installs Python 3.12 and the packages
uv run slimstore app               # opens http://127.0.0.1:8000 in your browser
```

The new page is being built view by view. Until it covers them, adding files and following them is on the first page, at http://127.0.0.1:8000/classic:

1. Paste a folder or file path and press **Process**, or upload files. PDFs are processed first, so recordings can match their pages.
2. Each file shows a progress bar, and goes to the Library when it's done.
3. Press **Open** to read a recording in time order: each slide with what was said while it was on screen. **Delete** removes Slimstore's results, never the file itself.

The first recording downloads the speech-to-text model, about 1.6 GB. For a quick try, use the small model: `uv run slimstore app --model tiny.en`. Everything stays on your laptop. The app only listens on `127.0.0.1`, and results go into `data/`, which git ignores. Stop the app with Ctrl+C.

There is also a command line: `uv run slimstore pdf add Roadmap.pdf` and `uv run slimstore process "Kick off.mp4"`.

## Documents

- [What we have done so far](docs/progress.md): where things stand.
- [Overview](docs/overview.md): the short version of the plan. Start here.
- [Requirements](docs/requirements.md): stakeholders, use cases, requirements, design and technical choices, with examples.
- [Research notes](docs/research-notes.md): the tools and methods we compared, with sources.

The diagrams are drawn with PlantUML. To redraw one after changing its `.puml` file, run `plantuml -tpng docs/design.puml`.

## Development

```bash
docker compose up -d --wait postgres   # the catalogue's database, on 127.0.0.1:5433
uv run pytest -m "not slow"     # the quick tests, about a minute
uv run pytest                   # everything; downloads a small speech-to-text model the first time
```

The tests make their own sample files with known slide timings (`tests/samples.py`) and keep them in pytest's cache folder between runs.

### The app's page

The page is a React app in `ui/`. Its build is committed in `src/slimstore/web/ui_build/`, so running the app needs no Node. Node 20.19 or newer is only needed to change the page:

```bash
npm --prefix ui ci              # once
npm --prefix ui run dev         # the page at http://127.0.0.1:5173, using the API of `uv run slimstore app`
npm --prefix ui test -- --run   # its tests
npm --prefix ui run build       # before committing: the Python tests fail when the build is older than ui/
```

After changing what the API replies, regenerate the page's types: `uv run python -m slimstore.web.openapi > ui/openapi.json`, then `npm --prefix ui run types`.

## Sample files

Put Ericsson's sample files in a folder named `data/`. Git ignores that folder, so the files are never uploaded.
