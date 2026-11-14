from __future__ import annotations

import bisect
import re
from html.parser import HTMLParser
from pathlib import Path

from markdown_it import MarkdownIt

from ffdrive.extraction.chapters import Draft, Split, cuts, made

HEADINGS = ("h1", "h2")  # a chapter starts at the highest of these the file uses
_LINE_END = re.compile(rb"\r\n|\r|\n")


def split_text(path: Path) -> Split:
    """A text file in chapters: Markdown and HTML at their top-level headings, plain text in content-defined
    chunks. Each chapter is cut into content-defined chunks, so a chapter repeated elsewhere repeats chunk by chunk.
    The units are byte ranges of the file, so putting them together gives the file byte for byte."""
    data = path.read_bytes()
    text = data.decode("utf-8", errors="surrogateescape")
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        starts = _markdown_headings(text, _line_starts(data))
    elif suffix in (".html", ".htm"):
        starts = _html_headings(text)
    else:
        starts = []
    if not starts:
        return _chunks(data)
    titled: list[tuple[str, str]] = []
    drafts: list[Draft] = []
    bounds = [(0, "Before the first heading"), *starts, (len(data), "")]
    for (start, title), (end, _) in zip(bounds, bounds[1:]):
        if end <= start:
            continue
        titled.append(("chapter", title))
        drafts += [Draft(len(titled) - 1, "range", None, a, b, data[a:b]) for a, b in cuts(data, start, end)]
    return made("bytes", titled, drafts)


def _chunks(data: bytes) -> Split:
    starts = _line_starts(data)
    titled, drafts = [], []
    for a, b in cuts(data, 0, len(data)):
        titled.append(("chunk", f"Lines {_line_of(starts, a)}–{_line_of(starts, b - 1)}"))
        drafts.append(Draft(len(titled) - 1, "range", None, a, b, data[a:b]))
    return made("bytes", titled, drafts)


def _line_starts(data: bytes) -> list[int]:
    """Where each line starts, a line ending at CR LF, CR or LF, as the Markdown parser counts lines."""
    return [0, *(match.end() for match in _LINE_END.finditer(data))]


def _line_of(starts: list[int], offset: int) -> int:
    return bisect.bisect_right(starts, offset)


def _markdown_headings(text: str, starts: list[int]) -> list[tuple[int, str]]:
    """Where each top-level heading starts, in bytes, with its words. Headings inside a list or a quote, and
    lines that only look like headings inside code, are not chapters."""
    tokens = MarkdownIt("commonmark").parse(text)
    found: dict[str, list[tuple[int, str]]] = {tag: [] for tag in HEADINGS}
    for at, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0 and token.tag in found and token.map:
            found[token.tag].append((starts[token.map[0]], tokens[at + 1].content.strip()))
    return next((found[tag] for tag in HEADINGS if found[tag]), [])


class _Headings(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: dict[str, list[tuple[tuple[int, int], list[str]]]] = {tag: [] for tag in HEADINGS}
        self.inside: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in HEADINGS:
            self.found[tag].append((self.getpos(), []))
            self.inside = tag

    def handle_endtag(self, tag):
        if tag == self.inside:
            self.inside = None

    def handle_data(self, data):
        if self.inside:
            self.found[self.inside][-1][1].append(data)


def _html_headings(text: str) -> list[tuple[int, str]]:
    reader = _Headings()
    reader.feed(text)
    reader.close()
    lines = text.split("\n")  # as the parser counts lines
    line_bytes = [0]
    for line in lines:
        line_bytes.append(line_bytes[-1] + len(line.encode("utf-8", errors="surrogateescape")) + 1)
    for tag in HEADINGS:
        if reader.found[tag]:
            return [(line_bytes[row - 1] + len(lines[row - 1][:column].encode("utf-8", errors="surrogateescape")),
                     " ".join("".join(words).split())) for (row, column), words in reader.found[tag]]
    return []
