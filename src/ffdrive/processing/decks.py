"""Adding PowerPoint decks (.pptx) to the catalogue: one slide for each slide of the deck, with its speaker notes.

The deck itself is kept as it is. Each slide's picture is kept as a lossless WebP in <data>/slides, as for a slide first
seen in a recording: the viewer shows it, and a recording that shows the slide is matched to it.

LibreOffice, when it is installed, draws the pictures as the deck shows them, hidden slides too, and its reading of each
page is the slide's text, as for a PDF: that holds what the slide shows, diagrams and charts included. Without it, each
slide is drawn from its text, placed where it stands on the slide, so that fingerprints and the viewer still work
offline; the processing log says so.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pymupdf
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.shapes.graphfrm import GraphicFrame
from pptx.shapes.group import GroupShape
from pptx.shapes.picture import Picture

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.fingerprint import phash_of
from ffdrive.core.kinds import LOCKED_OR_OLD_DECK, NOT_A_DECK, OLD_OFFICE
from ffdrive.processing.pictures import save_picture
from ffdrive.processing.pdfs import render_page
from ffdrive.core.probe import sha256_of
from ffdrive.storage.scan import document_details
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.processing.versions import rebuild_version_links

CONVERT_TIMEOUT_S = 300  # LibreOffice gets this long to draw a deck before the text-only pictures are used
SOFFICE_NAMES = ("soffice", "libreoffice")  # LibreOffice's command, as Homebrew and Linux packages name it
SOFFICE_PLACES = ("/Applications/LibreOffice.app/Contents/MacOS/soffice",  # where its installers put it
                  r"C:\Program Files\LibreOffice\program\soffice.exe",
                  r"C:\Program Files (x86)\LibreOffice\program\soffice.exe")
EMU_PER_POINT = 12700
WIDESCREEN = (960.0, 540.0)  # points; for a deck that does not give its slide size
TITLE_POINTS, BODY_POINTS, SMALLEST_POINTS = 36.0, 20.0, 6.0
_TITLES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}
_HIDDEN_TOO = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
NOWHERE = "ffdrive-offline-link-removed"  # a link's new target: a file that is not there, so nothing is fetched

Rect = tuple[float, float, float, float]  # x0, y0, x1, y1 in points from the slide's top left corner
_Transform = tuple[float, float, float, float]  # x scale, y scale, x shift, y shift: from a group's inside to the slide


class UnreadableDeckError(Exception):
    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class TextBox:
    """A piece of a slide's text and where it stands; None when the deck does not say."""

    text: str
    rect: Rect | None
    title: bool = False


@dataclass(frozen=True)
class DeckSlide:
    boxes: list[TextBox]  # the title first, then top to bottom and left to right
    notes: str  # the speaker notes, "" for none
    hidden: bool  # hidden in the slide show
    figures: list[Rect] = field(default_factory=list)  # pictures, charts and diagrams

    @property
    def text(self) -> str:
        return "\n".join(box.text for box in self.boxes)


def read_deck(path: Path) -> tuple[list[DeckSlide], tuple[float, float]]:
    """Every slide of a deck, in order, and the slides' width and height in points.

    Raises UnreadableDeckError for a file that is not a deck, a damaged one, or one saved with a password or in the
    format from before 2007; OSError when the file cannot be read at all.
    """
    with path.open("rb") as file:
        if file.read(len(OLD_OFFICE)) == OLD_OFFICE:
            raise UnreadableDeckError(path, LOCKED_OR_OLD_DECK)
    try:
        deck = Presentation(str(path))
        width, height = deck.slide_width, deck.slide_height
        size = (width / EMU_PER_POINT, height / EMU_PER_POINT) if width and height else WIDESCREEN
        return [_read_slide(slide) for slide in deck.slides], size
    except OSError:
        raise
    except Exception as error:  # a damaged deck can fail in many ways inside python-pptx and lxml
        raise UnreadableDeckError(path, NOT_A_DECK) from error


def _read_slide(slide) -> DeckSlide:
    boxes: list[TextBox] = []
    figures: list[Rect] = []
    _collect(slide.shapes, (1.0, 1.0, 0.0, 0.0), boxes, figures)
    boxes.sort(key=lambda box: (not box.title, box.rect is None, box.rect[1] if box.rect else 0,
                                box.rect[0] if box.rect else 0))
    notes = ""
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
        notes = "\n".join(_lines(slide.notes_slide.notes_text_frame.text))
    return DeckSlide(boxes, notes, slide._element.get("show") == "0", figures)


def _collect(shapes, transform: _Transform, boxes: list[TextBox], figures: list[Rect]) -> None:
    """The text and the figures of these shapes, those inside groups too, placed on the slide."""
    for shape in shapes:
        rect = _rect(shape, transform)
        if isinstance(shape, GroupShape):
            _collect(shape.shapes, _inside(shape, transform), boxes, figures)
        elif shape.has_table:
            rows = [" | ".join(" ".join(_lines(cell.text)) for cell in row.cells if not cell.is_spanned)
                    for row in shape.table.rows]
            rows = [row for row in rows if row.strip(" |")]
            if rows:
                boxes.append(TextBox("\n".join(rows), rect))
        elif shape.has_text_frame:
            lines = _lines(shape.text_frame.text)
            if lines:
                title = shape.is_placeholder and shape.placeholder_format.type in _TITLES
                boxes.append(TextBox("\n".join(lines), rect, title))
        elif isinstance(shape, (Picture, GraphicFrame)) and rect is not None:
            figures.append(rect)


def _lines(text: str) -> list[str]:
    """The lines of a text frame, a line break inside a paragraph too, without blank ones."""
    return [line.strip() for line in text.replace("\v", "\n").split("\n") if line.strip()]


def _rect(shape, transform: _Transform) -> Rect | None:
    if None in (shape.left, shape.top, shape.width, shape.height):
        return None
    sx, sy, dx, dy = transform
    x0, y0 = shape.left * sx + dx, shape.top * sy + dy
    return (x0 / EMU_PER_POINT, y0 / EMU_PER_POINT, (x0 + shape.width * sx) / EMU_PER_POINT,
            (y0 + shape.height * sy) / EMU_PER_POINT)


def _inside(group: GroupShape, transform: _Transform) -> _Transform:
    """How a group places its shapes: they are written in its own frame, which it stretches onto its box."""
    xfrm = group._element.xpath("./p:grpSpPr/a:xfrm")
    parts = {name: xfrm[0].find(f"{{http://schemas.openxmlformats.org/drawingml/2006/main}}{name}")
             for name in ("off", "ext", "chOff", "chExt")} if xfrm else {}
    if any(part is None for part in parts.values()) or not parts:
        return transform
    off, ext, ch_off, ch_ext = (parts[name] for name in ("off", "ext", "chOff", "chExt"))
    gx = int(ext.get("cx")) / int(ch_ext.get("cx")) if int(ch_ext.get("cx")) else 1.0
    gy = int(ext.get("cy")) / int(ch_ext.get("cy")) if int(ch_ext.get("cy")) else 1.0
    shift_x = int(off.get("x")) - int(ch_off.get("x")) * gx
    shift_y = int(off.get("y")) - int(ch_off.get("y")) * gy
    sx, sy, dx, dy = transform
    return gx * sx, gy * sy, shift_x * sx + dx, shift_y * sy + dy


def draw_card(slide: DeckSlide, size: tuple[float, float], width: int) -> np.ndarray:
    """A slide drawn from its text alone, `width` pixels wide: each piece of text where it stands, in the largest size
    that fits its box, and a grey box for each picture, chart or diagram."""
    with pymupdf.open() as doc:
        page = doc.new_page(width=size[0], height=size[1])
        for figure in slide.figures:
            box = pymupdf.Rect(figure) & page.rect
            if not box.is_empty:
                page.draw_rect(box, color=None, fill=(0.88, 0.88, 0.88))
        for text_box in slide.boxes:
            if text_box.rect is not None:
                _fit(page, text_box)
        return render_page(page, width)


def _fit(page: pymupdf.Page, text_box: TextBox) -> None:
    box = pymupdf.Rect(text_box.rect) & page.rect
    if box.is_empty:
        return
    size = TITLE_POINTS if text_box.title else BODY_POINTS
    while size >= SMALLEST_POINTS:
        if page.insert_textbox(box, text_box.text, fontsize=size, fontname="hebo" if text_box.title else "helv",
                               color=(0.1, 0.1, 0.1)) >= 0:  # negative: it did not fit, and nothing was written
            return
        size *= 0.85


def add_pptx(catalogue: Catalogue, pptx_path: Path, *, data_dir: Path, render_width: int = 960,
             progress: Callable[[float], None] | None = None) -> list[int]:
    """Add every slide of a deck, with its picture, text and speaker notes, and return the slide ids in order.

    A deck whose content is already in the catalogue, under any name, adds nothing. A deck that cannot be read raises
    UnreadableDeckError and adds nothing; one that stops partway adds nothing either, and leaves no pictures.
    """
    pptx_path = Path(pptx_path).resolve()  # stored absolute, so the pointer works from any folder
    sha256 = sha256_of(pptx_path)
    existing = catalogue.find_source_by_sha256(sha256)
    if existing is not None:
        return catalogue.slides_of_source(existing)
    slides, size = read_deck(pptx_path)
    slides_dir = Path(data_dir) / "slides"
    written: list[Path] = []
    try:
        with _artist(pptx_path, slides, size, render_width) as (draw, fallback_reason), catalogue.transaction():
            source_id = catalogue.add_source("pptx", pptx_path, pptx_path.stat().st_size, sha256,
                                             document_details(pptx_path, "pptx"))
            ids = []
            for index, slide in enumerate(slides):
                picture, text = draw(index)
                slide_id = catalogue.add_slide(source_id, phash_of(picture), text, page_number=index + 1,
                                               notes=slide.notes)
                written.append(save_picture(picture, slides_dir, slide_id))
                catalogue.set_slide_image(slide_id, written[-1])
                ids.append(slide_id)
                if progress is not None:
                    progress((index + 1) / len(slides))
            _log(catalogue, source_id, slides, fallback_reason)
            rebuild_version_links(catalogue)  # its name may make it a version of another document
            rebuild_pieces(catalogue, source_id)  # searchable by its words at once
            return ids
    except BaseException:
        for picture in written:
            picture.unlink(missing_ok=True)
        raise


@contextmanager
def _artist(deck: Path, slides: list[DeckSlide], size: tuple[float, float],
            width: int) -> Iterator[tuple[Callable[[int], tuple[np.ndarray, str]], str | None]]:
    """What draws a slide, by its index: its picture and its text. With it, why the text-only pictures are used, or
    None when LibreOffice draws them."""
    with tempfile.TemporaryDirectory(prefix="ffdrive-deck-") as folder:
        pdf, why = _to_pdf(deck, Path(folder))
        doc = None
        if pdf is not None:
            try:
                doc = pymupdf.open(pdf)
            except (pymupdf.FileDataError, RuntimeError):
                why = "LibreOffice could not convert it"
        if doc is not None and doc.page_count != len(slides):
            why = f"LibreOffice drew {doc.page_count} pages for the deck's {len(slides)} slides"
            doc.close()
            doc = None
        try:
            if doc is not None:
                yield (lambda i: (render_page(doc[i], width), _page_text(doc[i]))), None
            else:
                yield (lambda i: (draw_card(slides[i], size, width), slides[i].text)), why
        finally:
            if doc is not None:
                doc.close()


def _page_text(page: pymupdf.Page) -> str:
    """A drawn page's text, block by block from top to bottom and left to right: LibreOffice writes it in the order
    the shapes are drawn. Without the padding and blank lines that PyMuPDF's own sorting adds to mimic the layout."""
    blocks = page.get_text("blocks", sort=True)  # (x0, y0, x1, y1, text, number, type): type 0 is text
    lines = [line.strip() for block in blocks if block[6] == 0 for line in block[4].splitlines()]
    return "\n".join(line for line in lines if line)


def find_soffice() -> str | None:
    """LibreOffice's command: on the PATH, else where its installer puts it on macOS and Windows; None without it."""
    for candidate in (*SOFFICE_NAMES, *SOFFICE_PLACES):
        if found := shutil.which(candidate):
            return found
    return None


def _to_pdf(deck: Path, folder: Path) -> tuple[Path | None, str | None]:
    """The deck drawn by LibreOffice as a PDF in `folder`, hidden slides too; or None and why not.

    LibreOffice runs with a profile of its own in the folder, so a LibreOffice window open on the laptop neither blocks
    it nor is changed by it.
    """
    soffice = find_soffice()
    if soffice is None:
        return None, "LibreOffice is not installed"
    placed = _place_deck(deck, folder)
    command = [soffice, f"-env:UserInstallation={(folder / 'profile').as_uri()}", "--headless", "--norestore",
               "--nolockcheck", "--convert-to", _HIDDEN_TOO, "--outdir", str(folder / "out"), str(placed)]
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=hasattr(os, "killpg"))
    except OSError as error:
        return None, f"LibreOffice could not be started ({error.strerror or error})"
    try:
        process.wait(timeout=CONVERT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _stop(process)
        return None, f"LibreOffice took longer than {CONVERT_TIMEOUT_S // 60} minutes"
    pdf = folder / "out" / "deck.pdf"
    return (pdf, None) if pdf.is_file() and pdf.stat().st_size else (None, "LibreOffice could not convert it")


def _place_deck(deck: Path, folder: Path) -> Path:
    """The deck under a plain name in the folder, so the PDF LibreOffice writes has a known name, whatever the deck is
    called. A deck that links pictures, media or objects from outside gets a copy whose links point nowhere: some
    LibreOffice versions fetch them while drawing, and ffdrive never touches the network. Other decks get a link to
    them, or a copy where links cannot be made (Windows lets only administrators make them)."""
    placed = folder / "deck.pptx"
    if offline_copy(deck, placed):
        return placed
    try:
        placed.symlink_to(deck)
    except OSError:
        shutil.copyfile(deck, placed)
    return placed


def offline_copy(deck: Path, dest: Path) -> bool:
    """Write a copy of the deck, or of any Office file kept as parts with relationships (.docx, .xlsx), to `dest` in
    which every link to something outside it that could be loaded while it is drawn (a picture, a sound, a video, a
    linked object or chart data) points nowhere; hyperlinks, which are only followed when clicked, stay. False, and
    nothing written, when it links to nothing that could be loaded."""
    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(deck) as source:
        for item in source.infolist():
            if not item.filename.endswith(".rels") or item.file_size > 1 << 20:
                continue
            xml = source.read(item)
            if b'TargetMode="External"' not in xml:
                continue
            root = ElementTree.fromstring(xml)
            loads = [r for r in root if r.get("TargetMode") == "External" and not r.get("Type", "").endswith("/hyperlink")]
            for relationship in loads:
                relationship.set("Target", NOWHERE)
            if loads:
                ElementTree.register_namespace("", _RELATIONSHIPS)
                changed[item.filename] = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        if not changed:
            return False
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as copy:
            for item in source.infolist():
                copy.writestr(item, changed.get(item.filename) or source.read(item))
    return True


def _stop(process: subprocess.Popen) -> None:
    """Stop LibreOffice and the program it starts of its own: its whole process group on macOS and Linux, its process
    tree on Windows."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    except ProcessLookupError:  # it ended meanwhile
        pass
    process.wait()


def _log(catalogue: Catalogue, source_id: int, slides: list[DeckSlide], fallback_reason: str | None) -> None:
    """Tell, in the processing log, how the pictures were drawn, and what the deck holds beyond its slides."""
    run_id = uuid.uuid4().hex
    log = lambda event, message, data: catalogue.log(source_id, run_id, "slides", event, message, data)  # noqa: E731
    if fallback_reason is None:
        log("rendered", "LibreOffice drew each slide's picture as the deck shows it",
            {"renderer": "libreoffice", "slides": len(slides)})
    else:
        log("text-only fallback", f"Each slide's picture was drawn from its text, because {fallback_reason}: "
            "pictures, charts and diagrams show as grey boxes, and the text may sit differently than in the deck",
            {"renderer": "text-only fallback", "reason": fallback_reason, "slides": len(slides)})
    with_notes = sum(1 for slide in slides if slide.notes)
    if with_notes:
        log("notes", f"{with_notes} of {len(slides)} slides {'has' if with_notes == 1 else 'have'} speaker notes; "
            "they are kept with each slide", {"slides_with_notes": with_notes})
    hidden = sum(1 for slide in slides if slide.hidden)
    if hidden:
        log("hidden", f"{hidden} slide{' is' if hidden == 1 else 's are'} hidden in the slide show; "
            f"{'it is' if hidden == 1 else 'they are'} kept with the rest", {"hidden_slides": hidden})
