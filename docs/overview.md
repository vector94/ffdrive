# Data Storage Optimization: overview

*Last updated: 11 November 2026*

This is the short version. Everything here is explained in full, with examples, in the [main document](requirements.md). The tools and methods we compared are in the [research notes](research-notes.md).

## What we are building

Slimstore (a working name) is an app that frees up storage without losing information, and makes the content searchable and usable by AI. It is designed for any organisation, with Ericsson as the first example.

Ericsson's own example: a 2-hour, 1 GB recording becomes about 2 MB of text and slide pictures.

## What to do next

1. **Review the main document.** Look hardest at the 18 requirements marked "Added", because Ericsson did not ask for them, and at three calls that are not agreed yet:
   - the content owner as a fourth stakeholder
   - Clean-up as a Core use case
   - telling the content owner before their file is replaced (requirement 8.10)
2. **Go through the design picture and the technical choices.** Both are drafts.
3. **Before Friday, try the three risky pieces** on a public talk that has its slides (see "Needs a trial" below).
4. **At kickoff on Friday 13 November, ask the kickoff questions** and get Ericsson's sample files.
5. **Build in the order below.**

## Who it is for

- **Storage admin:** frees up storage. The main user.
- **Content owner:** decides whether their document or recording is important and must be left alone.
- **General users:** look things up in old recordings and documents.
- **AI and data team:** needs the content as clean, structured data.

## What it does: the 12 use cases

| # | Use case | In short | Priority |
|---|----------------------|----------------------------------------------|--------|
| 1 | Scan storage | See what is stored and what takes the space. | Core |
| 2 | Find duplicate files | Find the same file stored in several places. | Core |
| 3 | Process content | Break files into slides, text and spoken words. | Core |
| 4 | Find repeated parts | Find the same slide inside different files. | Next |
| 5 | See what is related | Copies, versions, shared slides, slides shown in recordings. | Next |
| 6 | Set the rules | What may be shrunk or deleted, and what is marked important. | Next |
| 7 | Shrink content | Make a much smaller version. The original stays for now. | Core |
| 8 | Clean up | Review the proposals, approve, remove, undo. | Core |
| 9 | See the savings | Space before and after, and the percentage saved. | Core |
| 10 | Search and ask | Find passages, and get answers with their sources. | Core |
| 11 | Use a smaller version | Read the text next to each slide. | Next |
| 12 | Get clean data | Structured data for AI and analysts. | Core |

Core means the app does not do what Ericsson asks without it. We plan to build all 12.

The main document has 56 functional and 25 non-functional requirements behind these.

## Rules the app must never break

- **Nothing is lost.** The only copy of something is never deleted, and an original goes only after its smaller version is made and checked.
- **Only exact matches count as duplicates.** The app never guesses.
- **The app proposes, people approve.** Content owners are told first.
- **Removing can be undone.**
- **Files are processed on our own machines** until Ericsson says otherwise.

## How it works

![How the app works inside](design.png)

- The storage admin's work runs along the top row: Scanner, Processor, Matcher, Shrinker, Clean-up.
- Every step writes what it learns into the Catalogue, the app's own record of every file, every slide and how they connect.
- Search and ask, Viewer, Export and Savings only read from the Catalogue.

## Current focus: processing a recording (draft)

![How one recording is processed](video-processing.png)

1. ffmpeg takes out the sound and one picture per second.
2. The sound becomes text with times: KB-Whisper for Swedish, Whisper for everything else.
3. Each picture is matched to the PDF slides. A match keeps only a pointer to the PDF slide. A picture that matches nothing is kept, and its text is read.
4. Each sentence is linked to the slide that was on screen when it was said.
5. The smaller version is built at one of three levels:
   - **A:** text and slides, about 2 MB for a two-hour recording.
   - **B:** level A plus compressed sound, about 16 to 24 MB.
   - **C:** a smaller video, for recordings that must stay as video.

## The tools (draft)

- **The app:** Python with FastAPI, React for the screens, SQLite for the catalogue.
- **Reading files:** SHA-256 fingerprints, PyMuPDF for PDFs, a perceptual hash for "looks the same", Tesseract for text on pictures.
- **Recordings:** ffmpeg, Whisper for speech to text (KB-Whisper for Swedish), and matching each picture to the known PDF slides.
- **Search and answers:** SQLite text search, EmbeddingGemma 2 for search by meaning, and a local language model through Ollama.

Everything runs on one laptop for now. The choices were checked against the latest tools on 11 November 2026.

## Needs a trial

We cannot be sure of these three until they run on real recordings:

- **Speech to text:** how fast and how accurate each engine is.
- **Finding the slides** in a video, and matching each one to the same slide in a PDF.
- **Search by meaning:** how often the right piece is found.

## Build order

1. **Skeleton:** the app starts, the catalogue exists, one empty screen.
2. **Scan, duplicates and savings** (use cases 1, 2, 9). This gives a first savings number.
3. **Process documents:** slides, text, fingerprints and repeated slides (use cases 3, 4).
4. **Process recordings:** speech to text, one picture per slide, the two linked (use case 3).
5. **Match recording slides to PDF slides,** and show the connections (use case 5).
6. **Shrink and viewer** (use cases 7, 11).
7. **Search, ask and export** (use cases 10, 12).
8. **Rules and clean-up** (use cases 6, 8).
9. **Finish:** tidy the screens, prepare the savings scenarios and the demo files.

## At the event

- **When and where:** Friday 13 to Sunday 15 November, Black Box, Ericsson, Karlskrona.
- **Day 1:** check-in at 09:30, challenge introductions from 10:30, building from 11:25 to 15:45. Teams lock at the end of the day.

**Questions to ask at kickoff that change what we build** (all 12 are in the main document):

- [ ] May the sample files leave our laptops or be sent to cloud services?
- [ ] May we bring code written before the event?
- [ ] Which types of recording should not be reduced to text and slides?
- [ ] Where should the smaller version of a recording live?
- [ ] How accurate must the text be before a video can be removed?

**What the final pitch must cover,** according to Ericsson's brief:

1. Which use cases we addressed.
2. How we solved them technically.
3. Percentage savings in data volume, by scenario.
4. A future-proof data strategy.
5. Further work, and problems that remain unsolved.
