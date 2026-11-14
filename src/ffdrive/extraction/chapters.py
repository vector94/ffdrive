from __future__ import annotations

import bisect
import hashlib
import zipfile
import zlib
from xml.etree import ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from fastcdc import fastcdc

METHOD = "chapters-1"  # a content split by any other method is split again
MIN_SHARED = 4096  # a smaller unit is never shared: it stays in its own file's flag file
CDC_MIN, CDC_AVERAGE, CDC_MAX = 2048, 8192, 32768  # content-defined chunks, in bytes
TEXT_TYPES = (".txt", ".md", ".markdown", ".html", ".htm")
ZIP_TYPES = (".docx", ".odt", ".pptx", ".odp")
SPLIT_TYPES = TEXT_TYPES + ZIP_TYPES + (".pdf",)


class CannotSplit(Exception):
    """A file that has the kind but not the inside it should, such as a .docx that is not a zip."""


@dataclass(frozen=True)
class Unit:
    """The smallest whole piece of a file that is stored once: a byte range of the file or of one of its parts, a
    whole part of a zip package, or one stream of a PDF, identified by the SHA-256 of its bytes."""

    ordinal: int
    chapter: int  # the chapter it belongs to
    kind: str  # range, part or stream
    part: str | None  # the zip member, or a PDF stream's object number and generation ("12 0")
    start: int | None  # for a range: where it starts and ends, in the file or in its part
    end: int | None
    size: int  # bytes
    packed: int  # what it takes in the file as stored: compressed in a zip, encoded in a PDF
    sha256: str


@dataclass(frozen=True)
class Chapter:
    """What a person sees: a chapter, section, slide, page, chunk of text, or the parts no chapter holds. Its SHA-256
    is that of its units' SHA-256s in order: two chapters are the same when all their units are."""

    ordinal: int
    kind: str  # chapter, section, slide, page, chunk or parts
    title: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Split:
    method: str
    layout: str  # bytes, zip or pdf: how the flag file puts the file back together
    chapters: list[Chapter]
    units: list[Unit]


@dataclass(frozen=True)
class Draft:
    """A unit before it is numbered."""

    chapter: int
    kind: str
    part: str | None
    start: int | None
    end: int | None
    data: bytes
    packed: int | None = None  # None: the bytes as they are

    def unit(self, ordinal: int) -> Unit:
        packed = len(self.data) if self.packed is None else self.packed
        return Unit(ordinal, self.chapter, self.kind, self.part, self.start, self.end, len(self.data), packed,
                    hashlib.sha256(self.data).hexdigest())


def splittable(path: Path) -> bool:
    return path.suffix.lower() in SPLIT_TYPES


def split(path: Path) -> Split:
    """A text, Office or OpenDocument, or PDF file in chapters and units. Raises CannotSplit for a file whose inside
    is not what its kind says."""
    from ffdrive.extraction import office, pdf, text  # here: they use this module's shapes

    suffix = path.suffix.lower()
    if suffix not in SPLIT_TYPES:
        raise CannotSplit(f"ffdrive does not split {suffix or 'files without an extension'}")
    splitter = text.split_text if suffix in TEXT_TYPES else office.split_package if suffix in ZIP_TYPES \
        else pdf.split_pdf
    try:
        return splitter(path)
    except (KeyError, IndexError, ValueError, RuntimeError, ET.ParseError, zipfile.BadZipFile, zlib.error) as error:
        # a file whose inside does not hold together, such as a deck naming a slide it lacks, an encrypted zip, or a damaged part
        raise CannotSplit(f"its inside does not hold together ({type(error).__name__}: {error})") from None


def _clean_title(title: str) -> str:
    """Keep chapter titles valid UTF-8 without NUL bytes, even when a plain-text file was decoded with surrogateescape."""
    return title.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace").replace("\x00", "")


def made(layout: str, titled: list[tuple[str, str]], drafts: list[Draft]) -> Split:
    """The split from chapters (kind, title) and units in file order; a chapter no unit fell in is left out."""
    units = [draft.unit(n) for n, draft in enumerate(drafts, start=1)]
    held: dict[int, list[Unit]] = {}
    for unit in units:
        held.setdefault(unit.chapter, []).append(unit)
    chapters, renumber = [], {}
    for index, (kind, title) in enumerate(titled):
        if index not in held:
            continue
        renumber[index] = len(chapters) + 1
        mine = held[index]
        chapters.append(Chapter(len(chapters) + 1, kind, _clean_title(title), sum(u.size for u in mine),
                                hashlib.sha256("\n".join(u.sha256 for u in mine).encode()).hexdigest()))
    units = [Unit(u.ordinal, renumber[u.chapter], u.kind, u.part, u.start, u.end, u.size, u.packed, u.sha256)
             for u in units]
    return Split(METHOD, layout, chapters, units)


def cuts(data: bytes, start: int, end: int, allowed: Iterable[int] | None = None) -> list[tuple[int, int]]:
    """The range start to end in content-defined chunks: the same bytes give the same cuts wherever they sit, so a
    line added near the top moves one cut. With `allowed`, each cut moves forward to the next allowed offset, such
    as the start of a paragraph."""
    if end <= start:
        return []
    offsets = [start + chunk.offset for chunk in fastcdc(data[start:end], CDC_MIN, CDC_AVERAGE, CDC_MAX)][1:]
    if allowed is not None:
        stops = sorted(offset for offset in allowed if start < offset < end)
        moved = []
        for offset in offsets:
            at = bisect.bisect_left(stops, offset)
            if at < len(stops) and (not moved or stops[at] > moved[-1]):
                moved.append(stops[at])
        offsets = moved
    bounds = [start, *offsets, end]
    return list(zip(bounds, bounds[1:]))


def deflated(data: bytes) -> int:
    """About what these bytes take inside a zip package."""
    return len(zlib.compress(data, 6))
