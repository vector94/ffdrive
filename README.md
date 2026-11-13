# ffdrive

ffdrive frees up storage without losing information, and makes the content searchable and usable by AI.

It turns long recordings into text and slides, finds duplicate files and repeated slides, and keeps everything searchable after the originals are removed. It is designed for any organisation. Its first use is Ericsson's Data Storage Optimization challenge at the Campor × BUILD Hackathon, 13 to 15 November 2026.


## Status

These parts work:

- **Processing a recording** into a small package of text and slides: speech to text, slide detection, matching to PDF pages and deck slides, linking each sentence to its slide, and the size before and after. The package holds `content.md` to read it in order, `transcript.vtt` to play it alongside and `chapters.vtt` to jump from slide to slide; level B also keeps the speech as sound. A processing log records why each step decided what it did. A slide whose text leaves out much of what is drawn is flagged, and so is a recording that is mostly continuous motion, such as a screen demo.
- **PDFs and PowerPoint decks**: each page or slide with its text, and a deck's speaker notes. Each PDF gets a smaller copy that loses nothing, checked page by page, and kept only when it is smaller.
- **Versions**: revisions of one document are linked by their document number or their name, such as Rev B and Rev C, and two versions compare slide by slide: what stayed, what changed (a changed number stands out), what was added and what was removed.
- **Scanning storage**: folders become places, exact and content-identical duplicates are found across them, and savings before and after are counted honestly (distinguishing restorable files waiting in `data/bin/` from bytes permanently purged, comparing three clean-up scenarios — *Duplicates only*, *Balanced clean-up*, and *Maximum shrinkage* — and weighing one-time processing compute against annual storage saved). Each file's date says where it came from: inside the file, its name, or when it was last changed.
- **Governance & Settings**: admins configure unchanged-days, importance score cutoffs, protected places, and glob patterns, and preview the exact file/byte impact across scanned places before saving. Content owners can lock any file as **Important** so clean-up never touches it and any open proposal on it is withdrawn. Place-level access rules control who can open each place across Search, Answers, Exports, and (when running with `--principal` or `--demo-personas`) the Library and Viewer.
- **Clean-up**: ffdrive proposes deleting extra copies and empty files, and downgrades that make files smaller, each with the reason and what stays. Nothing happens until it is approved; a deletion normally waits 7 days and a downgrade 30, or can be approved and carried out right away (`Approve & carry out now` / `cleanup approve --now`). Content owners receive pre-replacement **Owner notices** with one-click **Keep original** opt-out. A dedicated **Departing person's files** workflow separates a leaver's duplicate copies (safe to remove) from unique files (kept untouched for handover). What clean-up takes out waits in `data/bin/`, where it can be restored, and deleted copies leave a clickable `.ffdrive.html` pointer to the kept copy.
- **Search, ask & clean AI export**: one box for a word, a subject, a question or a request, across recordings, documents and pictures. It finds passages by their words, exact codes such as `4490`, their meaning and their slide pictures, and shows where each one is: the moment and slide in a recording, the page in a document. A question gets a short answer built only from those passages, with a link to each source, or a plain "nothing found". People only see what they may open where the files are stored, even after an original is deleted; a newer revision takes the place of an older one. Filtered, permission-safe, slide-deduplicated passages export in one click (or via `ffdrive export`) as **JSONL**, **JSON**, or **Markdown** with full provenance for downstream RAG and analytics.
- **The app**: **Library** (add files, follow them, open or delete each), **Viewer** (reads a recording in time order with Watch mode, Related tab, Check tab, and side-by-side slide version diffing), **Search** (hybrid multimodal search, grounded Q&A, and clean AI export), **Storage** (scan, places, interactive sunburst space map, duplicates, 3-scenario savings & compute ROI), **Clean-up** (proposals, owner notices, departing person's files, immediate or scheduled execution, restorable bin), and **Settings** (rule preview, important file locks, place access), plus an optional live **Viewing as** persona switcher (`--demo-personas`).

See [What we have done so far](docs/progress.md).

Not built yet (Stage 4 roadmap): the cross-document entity knowledge graph (`UC11`) and live Microsoft Graph / SharePoint cloud connectors (today folders are scanned from local or mounted drives).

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

To keep both answer models resident in memory so interactive questions stay well under 10 seconds without cold-swap delays, start Ollama with `OLLAMA_MAX_LOADED_MODELS=2` (for example `OLLAMA_MAX_LOADED_MODELS=2 ollama serve`). ffdrive also passes `keep_alive: "30m"` on every answer call and skips the extra multi-hop check when the first retrieval already strongly supports an answer.

Search by meaning uses EmbeddingGemma 2, which runs inside ffdrive. It is downloaded once, 1.5 GB into the Hugging Face cache, the first time files are indexed; after that it works offline. To fetch it before going offline, and to make files processed before search existed searchable, run `uv run ffdrive index`. Without it, search still finds passages by their words. Without Ollama, search still shows the passages it finds, without a written answer. On Linux, if OpenSearch stops at start with a message about `vm.max_map_count`, raise it with `sudo sysctl -w vm.max_map_count=262144`. Search's **Map** shows how files connect, up to two steps away: copies, versions, shared slides, documents that mention each other, and recordings that hold other recordings. It shows only what the viewer may open.

Two things to know before using search with files that are not open to everyone:

- **Who sees what.** `uv run ffdrive app --principal hr` makes the app filter the Library, Viewer, Search, Answers, and Clean Export to places open to `hr` (as well as those open to everyone, `*`). For live demonstrations of permission boundaries, pass `--demo-personas "Everyone:*;Engineer:eng;HR Lead:hr"` to show a live **Viewing as** switcher in the top bar. `uv run ffdrive place-access "HR folder" hr` (or the **Settings** page in the app) sets who may open each place. Under **Automatic scans**, a place can be scanned every few hours, or when it nears its storage limit; such scans only propose, and nothing is approved without an admin.
- **The search engine has no password.** OpenSearch listens only on this laptop (127.0.0.1:9200), but anything running on the laptop can read it, and in principle so could a malicious web page open in a browser on the same laptop. Fine for a demo on your own laptop; a real deployment needs OpenSearch's security plugin turned on.

### Start it

On every system, in the folder you cloned:

```bash
docker compose up -d --wait postgres opensearch   # the database on 127.0.0.1:5433, search on 127.0.0.1:9200
uv sync                                # installs Python 3.12 and the packages
uv run ffdrive add-user NAME --admin   # the first time only: make yourself an admin; it asks for a password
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

1. In **Library**, add a file or a folder by its path, or upload files. PDFs, decks, documents and pictures are processed first, so recordings can match their pages and slides. Tick **Also keep the speech as sound** to play recordings in Watch mode; it adds about 9 MB an hour.
2. Each file shows its steps, a bar and the time taken, and joins the list of files when it's done.
3. **Open** a recording to read it in time order: the slides on the left, the selected slide large, and on the right what was said, a **Related** tab (where the file is stored, the decks it shows, and the other files with the same slides) and a **Check** tab that says why each step decided what it did. With its speech kept as sound, press play and the slides follow. **Delete** removes ffdrive's results, never the file itself.
4. **Open** a PDF or a deck to read its pages, with a deck's speaker notes. **Related** lists its other versions and the recordings that show it; **Compare versions** puts two versions side by side, slide by slide.
5. In **Search**, type a word, a subject, a question or a request. Passages come with where each one is; a question also gets an answer with its sources, and **How this was found** shows each step. **Files** limits the search to recordings, documents or pictures; PDFs and decks count as documents.
6. In **Storage**, scan a folder as a place: what it holds, the identical files across places, and how much clean-up would save. The **Space map** shows where the space goes, folder by folder: click a folder to go into it. Scanning only reads files.
7. In **Clean-up**, **Find proposals** lists **Duplicates** (the extra copies of a file), **Downgrades** (files that could be made smaller) and **Empty files**, each with why, what stays and the space it frees. All are selected: untick any you do not want, then **Approve selected** or **Decline selected**. A deletion waits 7 days and a downgrade 30, so it can still be cancelled; then the app carries it out. What clean-up takes out waits in the **Bin**, which shows the space it holds: **Restore** puts a file back where it was, and **Save days** changes how long the bin keeps files.

The first recording downloads the speech-to-text model, about 1.6 GB. For a quick try, use the small model: `uv run ffdrive app --model tiny.en`. Everything stays on your laptop. The app only listens on `127.0.0.1`, and results go into `data/`, which git ignores. Stop the app with Ctrl+C.

There is also a command line: `uv run ffdrive add Roadmap.pdf "Radio review.pptx" Report.docx` adds files read page by page, each the way its kind is added (`pdf add` and `pptx add` do one kind), and `uv run ffdrive process --level B "Kick off.mp4"` processes a recording. Each command brings the search index up to date when search is running. `uv run ffdrive savings --scenarios` prints storage savings, three clean-up scenarios, bin vs purged space, and processing compute cost vs storage saved. `uv run ffdrive export --format jsonl -o corpus.jsonl` exports permission-filtered, slide-deduplicated passages with full provenance and every detail of each file (`jsonl`, `json`, or `markdown`); `--format bundle -o ai-data.zip` adds each slide's picture, the speech kept as sound and the transcripts, in one zip that the Search page also offers. `uv run ffdrive place-access "HR folder" hr` says who may see a place's files (`*` is everyone, the default); `uv run ffdrive access-log audit.csv` imports a storage access log (columns `path` and `time`; a `user` column is read but not kept), so files opened often count as more important and are not proposed for shrinking; `uv run ffdrive reindex` builds the search index again from the catalogue. `uv run ffdrive cleanup propose` lists what could go or be made smaller, each with a number: `cleanup approve 3 4` approves proposals 3 and 4 (`--now` marks them due right away), `cleanup expedite 3` brings an approved mark forward, `cleanup notices` prints owner pre-replacement notices (`cleanup keep 3` opts out), `cleanup important /path/to/file` locks a file against clean-up, `cleanup leaver --owner erik --propose` separates a departing person's safe duplicate copies from unique handover files, and `cleanup run` carries out what is due and deletes for good what the bin has kept long enough. `cleanup bin` lists what waits in the bin, `cleanup restore 3` puts number 3 back where it was, and `cleanup settings --copies-days 30 --replaced-days 90` sets how long the bin keeps files; `cleanup --help` lists the rest.

## Documents

- [Recording pipeline](docs/recording-pipeline.md) ([Word / Docs `.docx`](docs/recording-pipeline.docx)): full-fledged architecture and step-by-step specification of how a recording becomes slides, linked text and a `.ffdrive` package, with all diagrams embedded.
- [What we have done so far](docs/progress.md): where things stand across the full MVP.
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

The app's page is a React app in `ui/`. Its build is committed in `src/ffdrive/web/ui_build/`, so running the app needs no Node; changing the page does.

1. Install Node 20.19 or newer: `brew install node` on macOS, `winget install --id OpenJS.NodeJS.LTS -e` on Windows, and on Linux from [nodejs.org](https://nodejs.org/en/download): the packages of many distributions are older.
2. Install the page's packages: `npm --prefix ui ci`.
3. While working, run `npm --prefix ui run dev` next to `uv run ffdrive app`. The page is then at http://127.0.0.1:5173, and it passes its calls to the API on to the app. Its tests run with `npm --prefix ui test -- --run`.
4. Before committing, run `npm --prefix ui run build`. The Python tests fail when the committed build is older than `ui/`.

After changing what the API replies, regenerate the page's types: `uv run python -m ffdrive.web.openapi > ui/openapi.json`, then `npm --prefix ui run types`.

## Sample files

Put Ericsson's sample files in a folder named `data/`. Git ignores that folder, so the files are never uploaded.
