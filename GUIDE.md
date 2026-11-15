# ffdrive guide

Everything that didn't fit on the [front page](README.md): what ffdrive does in detail, what each page is for, which files it reads, and the full setup.

**Contents:** [The problem](#the-problem) · [Results](#results) · [How it works](#how-it-works) · [What it does](#what-it-does) · [A quick tour](#a-quick-tour) · [What it works with](#what-it-works-with) · [Setup](#setup) · [Linux and Windows](#linux-and-windows) · [For developers](#for-developers) · [How it's built](#how-its-built) · [License](#license)

---

## The problem

- **Storage fills up**, and when it does, people start deleting files.
- **Deleting a recording loses everything in it:** every word that was said and every slide that was shown.
- **Most of the space isn't in copies.** It's in long videos of meetings and talks, where the screen shows the same slide for minutes.

---

## Results

Measured in our tests on real meeting recordings and slide decks:

| 🎞️ **98% smaller** | 📁 **97% less space** | 📄 **Almost 0%** |
| :---: | :---: | :---: |
| A 220 MB recorded talk became 4.3 MB, with its slides, words and voice. | A 1.67 GB folder of recordings and decks, after counting ffdrive's own files. | What you free by only deleting copies: the space is in the video. |

---

## How it works

<p align="center">
  <img src="docs/diagrams/how-it-works-plain.png" alt="How ffdrive works: it looks inside folders, keeps the knowledge, and people approve the clean-up">
</p>

Most of ffdrive is plain code that we can test, and it uses AI only where it helps. You choose one of three video engines in Settings: **Mint** is the fastest, **Ginger** matches what is said with what is on screen, and **Saffron** asks a local AI model only when it's unsure.

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src=".github/readme/versions.png" alt="Two versions of the same presentation, with the current and the earlier one marked"><br>
      <sub>Versions: ffdrive reads each document's own details, not just its name</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src=".github/readme/compare.png" alt="Two versions of a slide side by side, with the changed words highlighted"><br>
      <sub>What changed between two versions, highlighted</sub>
    </td>
  </tr>
</table>

---

## What it does

**1. Finds the waste without changing anything.**
ffdrive looks through the folders you choose, such as team sites and personal drives; it calls them *places*. It finds identical copies, older versions of the same document, and short videos that were cut from a longer recording.

**2. Shrinks recordings but keeps the knowledge.**
Most meeting recordings are slides and talking. ffdrive keeps the slides that were shown, every sentence that was said and when, and the voice if you want it. Everything else goes. In our tests, recordings came out 94–98% smaller with the voice kept: a 220 MB talk became a 4.3 MB package. When a slide in a video matches a presentation you already have, ffdrive points to that file instead of keeping a blurry copy. In beta, it can also rebuild a playable video from the small package, or turn a talk into an editable slide deck.

**3. Keeps everything easy to find.**
Search finds a slide, a sentence or a document, even a slide that was only ever shown in a video. You can also ask a question in plain language. The answer names the files it came from, or says clearly that nothing in your files answers it.

**4. Cleans up safely.**
- ffdrive *proposes* clean-up, and an admin decides.
- Owners hear about it before their files change, and can keep the original.
- The only copy of anything is never deleted.
- Removed files wait in a bin and come back with one click: copies for 30 days, originals replaced by a smaller version for 90.
- Where a copy was removed, a small link file points to the one that was kept.

The one exception is on by default and can be switched off in Settings: a video that is only a cut from a longer recording ffdrive keeps is approved automatically. It still goes to the bin first.

**5. Shows honest numbers.**
The Savings page keeps the space really freed apart from what open proposals *could* free, and counts the space ffdrive's own files take.

---

## A quick tour

| Page | What you can do there | Who |
| :--- | :--- | :--- |
| **Library** | Add files and folders, follow their processing, and sort and filter what is there | Everyone; adding is for admins |
| **Viewer** | Read a recording as slides with what was said, play it back with the voice, and compare two versions side by side | Everyone |
| **Search** | Find slides, sentences and documents, and see on a map how files are connected. Admins can also download clean data for AI tools | Everyone |
| **Ask** | Ask questions, and follow-up questions, and get answers with numbered sources | Everyone |
| **Storage** | Choose the places to look at, see what takes space and where, find duplicates, and follow the savings | Admins |
| **Clean-up** | Approve, decline or postpone proposals, handle a departing colleague's files, and restore files from the bin | Admins |
| **Users** | Create accounts, choose who is an admin, and reset passwords | Admins |
| **Settings** | Set the clean-up rules, mark files as important, choose who may see each place, plan automatic scans, and choose how slides are picked out of videos | Admins |

**Who sees what:** Settings can limit each place to certain teams. ffdrive is started for the teams it serves, and leaves out of the Library, Search and Ask any file they may not open.

---

## What it works with

- **Recordings:** meeting videos and audio files (MP4, MOV, MKV, MP3, WAV and more)
- **Presentations and PDFs:** PowerPoint decks and PDF files
- **Documents:** Word, Excel, OpenDocument, plain text, web pages and e-books
- **Chats:** Outlook messages (`.msg`), such as a Teams meeting chat, lined up with its recording
- **Pictures:** PNG, JPEG, TIFF and more, with the text in them read

---

## Setup

ffdrive was made and tested on a Mac. Install the tools it uses:

```bash
brew install uv ffmpeg tesseract qpdf ollama
brew install --cask docker libreoffice
```

Then, in this folder, with Docker running:

```bash
docker compose up -d --wait postgres opensearch   # start the database and the search engine
uv sync                                           # install ffdrive
uv run ffdrive add-user admin --admin             # first time only: create your admin account
uv run ffdrive app                                # opens http://127.0.0.1:8000
```

If port 8000 is already in use, add `--port 8010` to the last command. The first recording you add downloads the speech-to-text model once (about 1.6 GB).

**For written answers in Ask** (optional), start Ollama and download two local AI models:

```bash
OLLAMA_MAX_LOADED_MODELS=2 ollama serve &
ollama pull nimble:9b-q4_K_M
ollama pull gemma4:e4b-it-qat
```

Without them everything else still works, and Ask shows the passages that match instead of a written answer.

> **Before you share it:** the search engine runs here without a password, which is fine on one laptop. Turn on its security before putting ffdrive on a shared server.

---

## Linux and Windows

These were not tested recently.

**Linux (Debian, Ubuntu):**

```bash
sudo apt update && sudo apt install ffmpeg tesseract-ocr libreoffice-writer libreoffice-calc libreoffice-impress qpdf
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -fsSL https://ollama.com/install.sh | sh
```

You also need Docker. If the search engine stops at startup with a message about `vm.max_map_count`, run `sudo sysctl -w vm.max_map_count=262144`.

**Windows (PowerShell):**

```powershell
winget install --id astral-sh.uv -e
winget install --id Gyan.FFmpeg -e
winget install --id UB-Mannheim.TesseractOCR -e
winget install --id Docker.DockerDesktop -e
winget install --id TheDocumentFoundation.LibreOffice -e
winget install --id QPDF.QPDF -e
winget install --id Ollama.Ollama -e
```

Then follow the same steps as on a Mac.

---

## For developers

**Commands.** Everything the app does can also be run from the terminal. `uv run ffdrive --help` lists every command, for example `scan`, `add`, `process`, `search`, `ask`, `export` and `cleanup`.

Useful options for `ffdrive app`:
- `--model tiny.en` uses a small speech-to-text model, for quick tries.
- `--demo-personas 'Everyone=*|RAN Team=ran-team|HR=hr-only'` adds a **Viewing as** switcher, to show what each team may see.

Which video engine picks the slides out of recordings, and how, is set in [`ffdrive.toml`](ffdrive.toml) or on the Settings page.

**Tests.** The tests make their own sample recordings, PDFs and decks, so no test data is needed.

```bash
docker compose up -d --wait postgres opensearch
uv run pytest -m "not slow"       # everything except the speech-to-text tests
uv run pytest                     # everything
npm --prefix ui test -- --run     # the web interface
```

**The web interface (`ui/`).** A built copy is kept in `src/ffdrive/web/ui_build/`, so running the app needs no Node.js. To change the interface (Node 20.19 or later):

```bash
npm --prefix ui ci
npm --prefix ui run dev           # live preview on http://127.0.0.1:5173, using the app on port 8000
npm --prefix ui run build         # build before committing; a test checks the build is up to date
```

If you change what the server sends, regenerate its description first:

```bash
uv run python -m ffdrive.web.openapi > ui/openapi.json.new && mv ui/openapi.json.new ui/openapi.json
npm --prefix ui run build
```

---

## How it's built

- [How ffdrive is built](docs/architecture.md)
- [How a recording is processed](docs/recording-pipeline.md)

---

## License

ffdrive is released under the [MIT License](LICENSE). The face-detection model it includes keeps its own MIT License: see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
