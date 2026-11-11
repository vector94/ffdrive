# Slimstore

Slimstore frees up storage without losing information, and makes the content searchable and usable by AI.

It turns long recordings into text and slides, finds duplicate files and repeated slides, and keeps everything searchable after the originals are removed. It is designed for any organisation. Its first use is Ericsson's Data Storage Optimization challenge at the Campor × BUILD Hackathon, 13 to 15 November 2026.

Slimstore is a working name.

## Status

Planning. There is no code yet.

## Documents

- [Overview](docs/overview.md): the short version. Start here.
- [Requirements](docs/requirements.md): stakeholders, use cases, requirements, design and technical choices, with examples.
- [Research notes](docs/research-notes.md): the tools and methods we compared, with sources.

The two diagrams are drawn with PlantUML. To redraw one after changing its `.puml` file, run `plantuml -tpng docs/design.puml`.

## Development

```bash
brew install ffmpeg tesseract   # once
uv sync
uv run pytest -m "not slow"     # the quick tests
uv run pytest                   # everything; downloads a small speech-to-text model the first time
```

The tests make their own sample files with known slide timings (`tests/samples.py`) and keep them in pytest's cache folder between runs.

## Sample files

Put Ericsson's sample files in a folder named `data/`. Git ignores that folder, so the files are never uploaded.
