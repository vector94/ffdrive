# ffdrive

ffdrive frees up storage without losing information, and makes the content searchable and usable by AI.

It turns long recordings into text and slides, finds duplicate files and repeated slides, and keeps everything searchable after the originals are removed. It is designed for any organisation. Its first use is Ericsson's Data Storage Optimization challenge at the Campor × BUILD Hackathon, 13 to 15 November 2026.


## Status

These parts work:

- **Processing a recording** into a small package of text and slides: speech to text, slide detection, matching to PDF pages and deck slides, linking each sentence to its slide, and the size before and after. The package holds `content.md` to read it in order, `transcript.vtt` to play it alongside and `chapters.vtt` to jump from slide to slide; level B also keeps the speech as sound. A processing log records why each step decided what it did. A slide whose text leaves out much of what is drawn is flagged, and so is a recording that is mostly continuous motion, such as a screen demo.
- **PDFs and PowerPoint decks**: each page or slide with its text, and a deck's speaker notes. Each PDF gets a smaller copy that loses nothing, checked page by page, and kept only when it is smaller.
- **Versions**: revisions of one document are linked by their document number or their name, such as Rev B and Rev C, and two versions compare slide by slide: what stayed, what changed (a changed number stands out), what was added and what was removed.
- **Scanning storage**: folders and shared sites become places (with optional timed scans and drive-full scan triggers), skip rules leave out unwanted paths, exact and content duplicates are found across places, and savings before and after are counted with ffdrive's own data included. Each file's date says where it came from: inside the file, its name, or when it was last changed.
- **Clean-up and importance**: ffdrive scores each file's importance from `0` to `1` using modification age and recent openings (from imported CSV access logs, newer scan access times, and viewer openings), proposes deleting extra copies and empty files, and proposes downgrades below the importance cut-off. Proposals for important files start unticked, and any file can be snoozed for 30 days or kept forever. Nothing happens until approved; a deletion then waits 7 days and a downgrade 30 so it can still be cancelled. Once carried out, a clean-up is permanent: a deleted file is removed and a downgraded one is replaced.
- **Search, answers, and relation map**: one box for a word, a subject, a question or a request, across recordings, documents and pictures, with a **Passages** view and a two-step **Map** of how files connect (`same_content`, `version_of`, `shares_slides`, `same_topic`, `mentions`). Passages show the exact moment and slide in a recording or page in a document, and a question gets a cited answer built from those passages. Per-place viewer lists on **Settings** control who sees each place, and **View as** on **Search** previews another viewer's access list. Everything runs on the laptop.
- **The app**: **Library** (path browser, upload into a scanned place or `data/uploads`, processing queue, recording and document viewers with version comparison), **Search** (passages, cited answers, and two-step file relation map), **Storage** (scan, places, space map, duplicates, savings), **Clean-up** (proposals, snooze controls, scheduled marks), and **Settings** (size thresholds, importance cut-off, skip and important rules, access-log import, place viewer lists, and automatic scans).

See [What we have done so far](docs/progress.md).

Planned next: clean-up for a leaver's files, and notifying the content owner before a file is replaced by a smaller version.

## Run the app

ffdrive runs on macOS and Linux; its tests pass on both (Linux: Debian 12). Windows should work too, but nobody has tried it yet: tell us what breaks. It needs:

- [uv](https://docs.astral.sh/uv/), which installs Python 3.12 and ffdrive's packages,
- ffmpeg, to read recordings,
- Tesseract, to read the text on slides,
- Docker, for the catalogue's PostgreSQL database.

LibreOffice turns Office and OpenDocument files (DOCX, XLSX, ODT, ODP) into pages; without it, ffdrive cannot read them, and says so. It also draws PowerPoint slides as the deck shows them; without it, each slide is drawn from its text. When a file links pictures or objects from elsewhere, LibreOffice gets a copy in which those links point nowhere, so it fetches nothing from the network. qpdf writes the smaller PDF copies; without it, PyMuPDF does.

### macOS

```bash
brew install uv ffmpeg tesseract
brew install --cask docker        # Docker Desktop: open it once
brew install --cask libreoffice   # for Office files and decks
brew install qpdf                 # optional
```

### Linux (Debian, Ubuntu)

```bash
sudo apt update
sudo apt install ffmpeg tesseract-ocr
curl -LsSf https://astral.sh/uv/install.sh | sh   # uv
sudo apt install libreoffice-writer libreoffice-calc libreoffice-impress   # for Office files and decks
sudo apt install qpdf                                                    # optional
```

For Docker, install Docker Engine with its Compose plugin as [Docker's guide](https://docs.docker.com/engine/install/) says for your distribution, then let your user run it: `sudo usermod -aG docker $USER`, and log in again.

On Fedora, install `tesseract`, `qpdf`, `libreoffice-writer`, `libreoffice-calc` and `libreoffice-impress` with `dnf`, and ffmpeg from [RPM Fusion](https://rpmfusion.org/): Fedora's own `ffmpeg-free` leaves out common video formats.

### Windows (not tried yet)

In PowerShell:

```powershell
winget install --id astral-sh.uv -e
winget install --id Gyan.FFmpeg -e
winget install --id UB-Mannheim.TesseractOCR -e
winget install --id Docker.DockerDesktop -e
winget install --id TheDocumentFoundation.LibreOffice -e   # for Office files and decks
winget install --id QPDF.QPDF -e                           # optional
```

Then open a new terminal, so it finds the new programs. If `tesseract --version` says it cannot be found, add `C:\Program Files\Tesseract-OCR` to your PATH. ffdrive finds LibreOffice in the folder its installer uses.

### Search and answers

Search runs in OpenSearch, which Docker starts next to the database. Answers are written by two models that run on your laptop in [Ollama](https://ollama.com):

```bash
brew install ollama && brew services start ollama   # macOS
curl -fsSL https://ollama.com/install.sh | sh       # Linux
winget install --id Ollama.Ollama -e                # Windows
ollama pull nimble:9b-q4_K_M                        # decides whether the passages found answer a question
ollama pull gemma4:e4b-it-qat                       # writes the answer from them
```

Search by meaning uses EmbeddingGemma 2, which runs inside ffdrive. It is downloaded once, 1.5 GB into the Hugging Face cache, the first time files are indexed; after that it works offline. To fetch it before going offline, and to make files processed before search existed searchable, run `uv run ffdrive index`. Without it, search still finds passages by their words. Without Ollama, search still shows the passages it finds, without a written answer. On Linux, if OpenSearch stops at start with a message about `vm.max_map_count`, raise it with `sudo sysctl -w vm.max_map_count=262144`.

Two things to know before using search with files that are not open to everyone:

- **Who sees what.** `uv run ffdrive app --principal hr` makes the app search and answer as someone allowed in the places open to `hr`, as well as those open to everyone; `uv run ffdrive place-access "HR folder" hr` says who may open a place. This limits search and answers only: the Library and the viewer still show every file, so do not give the app to someone who may not see everything yet.
- **The search engine has no password.** OpenSearch listens only on this laptop (127.0.0.1:9200), but anything running on the laptop can read it, and in principle so could a malicious web page open in a browser on the same laptop. Fine for a demo on your own laptop; a real deployment needs OpenSearch's security plugin turned on.

### Start it

On every system, in the folder you cloned:

```bash
docker compose up -d --wait postgres opensearch   # the database on 127.0.0.1:5433, search on 127.0.0.1:9200
uv sync                                # installs Python 3.12 and the packages
uv run ffdrive app                   # opens http://127.0.0.1:8000 in your browser
```

ffdrive processes these files:

| Kind | Files | How it reads them |
|---|---|---|
| Recordings | MP4, MOV, M4V, MKV, WebM, AVI, WMV, M4A, MP3, WAV, AAC, OGG, FLAC | Speech to text, one picture per slide, each sentence linked to its slide |
| PDFs | PDF | One slide per page, with the page's own text; a smaller copy when one loses nothing |
| PowerPoint decks | PPTX | One slide per slide, with its speaker notes, hidden slides too |
| Documents | TXT, MD, HTML, HTM, XHTML, SVG, EPUB, XPS, FB2, MOBI, CBZ, DOCX, XLSX, ODT, ODP | One slide per page, with the page's own text and the pictures embedded in it; LibreOffice first turns the Office and OpenDocument files into PDF. A CBZ is pictures, so it is read like pictures |
| Pictures | PNG, JPG, JPEG, GIF, BMP, TIF, TIFF, WebP | One slide per page, its text read by Tesseract |

A recording's smaller version, a PDF's smaller copy, and a document's or a picture's package go into `data/out/<name>.ffdrive`. Every package has the same shape: `manifest.json` and the folders `slides/`, `thumbnails/` and `figures/`, left empty when the file has nothing for them.

1. In **Library**, add a file or folder by typing or browsing its path, or upload files (into `data/uploads` or directly into a folder of a scanned place, with an option to mark uploaded files important). PDFs, decks, documents and pictures are processed first, so recordings can match their pages and slides. Tick **Also keep the speech as sound** to play recordings in Watch mode; it adds about 9 MB an hour.
2. Each file shows its steps, a bar and the time taken, and joins the list of files when it's done.
3. **Open** a recording to read it in time order: the slides on the left, the selected slide large, and on the right what was said, a **Related** tab (where the file is stored, the decks it shows, and the other files with the same slides) and a **Check** tab that says why each step decided what it did. With its speech kept as sound, press play and the slides follow. **Delete** removes ffdrive's results, leaving the original file on disk untouched.
4. **Open** a PDF or a deck to read its pages, with a deck's speaker notes. **Related** lists its other versions and the recordings that show it; **Compare versions** puts two versions side by side, slide by slide.
5. In **Search**, type a word, a subject, a question or a request, and optionally set **View as** to test another viewer's permissions. On **Passages**, hits come with where each one is and a **Show on map** link; a question also gets a cited answer, and **How this was found** shows each step. On **Map**, click any node to centre the two-step relation graph on that file while keeping earlier centres on the trail.
6. In **Storage**, scan a folder as a place: what it holds, the identical files across places, and how much clean-up would save. The **Space map** shows where the space goes, folder by folder: click a folder to go into it. Scanning only reads files.
7. In **Clean-up**, **Find proposals** lists **Duplicates** (the extra copies of a file), **Downgrades** (files that could be made smaller) and **Empty files**, each with why, what stays and the space it frees. Proposals for important files start unticked, and **Keep forever** or **Ask again in 30 days** suppresses unwanted proposals. A deletion waits 7 days and a downgrade 30, so it can still be cancelled; then the app carries it out permanently.
8. In **Settings**, set large-file size thresholds, the importance cut-off, skip rules and important rules, import storage access logs (CSV), edit who may view each place, and configure automatic timed or drive-full scans per place.

The first recording downloads the speech-to-text model, about 1.6 GB. For a quick try, use the small model: `uv run ffdrive app --model tiny.en`. Everything stays on your laptop. The app only listens on `127.0.0.1`, and results go into `data/`, which git ignores. Stop the app with Ctrl+C.

There is also a command line: `uv run ffdrive add Roadmap.pdf "Radio review.pptx" Report.docx` adds files read page by page, each the way its kind is added (`pdf add` and `pptx add` do one kind), and `uv run ffdrive process --level B "Kick off.mp4"` processes a recording. Each command brings the search index up to date when search is running. `uv run ffdrive place-access "HR folder" hr` says who may see a place's files in search and answers (`*` is everyone, the default); `uv run ffdrive access-log access.csv` imports an access log CSV; `uv run ffdrive reindex` builds the search index again from the catalogue. `uv run ffdrive cleanup propose` lists what could go or be made smaller, each with a number: `cleanup approve 3 4` approves proposals 3 and 4, and `cleanup run` carries out what is due, as the app does by itself while it runs; `cleanup --help` lists the rest.

## Documents

- [Architecture](docs/architecture.md): package layers, data flow, database migrations, API routes, and extension recipes.
- [What we have done so far](docs/progress.md): where things stand.
- [Overview](docs/overview.md): the short version of the plan. Start here.
- [Requirements](docs/requirements.md): stakeholders, use cases, requirements, design and technical choices, with examples.
- [Research notes](docs/research-notes.md): the tools and methods we compared, with sources.

The diagrams are drawn with PlantUML. To redraw one after changing its `.puml` file, run `plantuml -tpng docs/design.puml`.

## Development

```bash
docker compose up -d --wait postgres   # the catalogue's database, on 127.0.0.1:5433
uv run pytest -m "not slow"     # the quick tests, about three minutes
uv run pytest                   # everything; downloads a small speech-to-text model the first time
```

The tests make their own sample files with known slide timings (`tests/samples.py`) and keep them in pytest's cache folder between runs. Their narration is spoken by `say` on macOS, or by espeak-ng on Linux (`sudo apt install espeak-ng`); without either, the tests that need the samples are skipped. The document samples need LibreOffice, and the MOBI one also Calibre (`brew install --cask calibre`); without them, those tests are skipped. Run the tests as a normal user, not as root: root can read every file, so the tests about files that cannot be read would fail. The tests make a database of their own, and drop it at the end, on the server `FFDRIVE_DATABASE_URL` names, else on the local Docker one.

## Changing the UI

The app's page is a React app in `frontend/`. Its build is committed in `frontend/dist/`, so running the app needs no Node; changing the page does.

1. Install Node 20.19 or newer: `brew install node` on macOS, `winget install --id OpenJS.NodeJS.LTS -e` on Windows, and on Linux from [nodejs.org](https://nodejs.org/en/download): the packages of many distributions are older.
2. Install the page's packages: `npm --prefix frontend ci`.
3. While working, run `npm --prefix frontend run dev` next to `uv run ffdrive app`. The page is then at http://127.0.0.1:5173, and it passes its calls to the API on to the app. Its tests run with `npm --prefix frontend test -- --run`.
4. Before committing, run `npm --prefix frontend run build`. The Python tests fail when the committed build is older than `frontend/`.

After changing what the API replies, regenerate the page's types: `uv run python -m ffdrive.web.openapi > frontend/openapi.json`, then `npm --prefix frontend run types`.

## Sample files

Put Ericsson's sample files in a folder named `data/`. Git ignores that folder, so the files are never uploaded.
