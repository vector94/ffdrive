"""Small PDFs and PowerPoint decks made for the tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
import pymupdf
from pptx import Presentation

# A slide: its title, its bullet points and its speaker notes ("" for none).
Slide = tuple[str, list[str], str]

# A deck of two slides, the first with speaker notes.
SLIDES = [("Radio 4490", ["Baseband uses chip X9", "Output 120 W"], "Check thermal margin before the review"),
          ("Thermal budget", ["Fan speed 40%", "Heat sink rev C"], "")]


# Three revisions of one document: the baseband slide changes each time, Rev C adds a slide and drops the appendix.
REV_A = ["Title: Radio 4490", "Baseband: Radio 4490 uses chip X8 at 125W", "Legacy appendix"]
REV_B = ["Title: Radio 4490", "Baseband: Radio 4490 uses chip X9 at 120W", "Legacy appendix"]
REV_C = ["Title: Radio 4490", "New thermal overview slide", "Baseband: Radio 4490 uses chip X10 at 115W"]


def make_pdf_with_meta(path: Path, *, mod_date: str | None = None, creation_date: str | None = None,
                       subject: str | None = None, pages: tuple[str, ...] = ("Roadmap",)) -> Path:
    """A PDF with one line of text per page and only the dates and subject given in its properties."""
    with pymupdf.open() as doc:
        for text in pages:
            doc.new_page().insert_text((72, 72), text, fontsize=24)
        doc.set_metadata({"modDate": mod_date or "", "creationDate": creation_date or "", "subject": subject or ""})
        doc.save(path)
    return path


def make_deck(path: Path, pages: list[str], footer: str | None = None) -> Path:
    """A 16:9 PDF with one slide per text, the text written large near the top. `footer`, such as
    "Ericsson Internal | Page {n}", is written small at the bottom of each slide, with its slide number."""
    with pymupdf.open() as doc:
        for n, text in enumerate(pages, start=1):
            page = doc.new_page(width=960, height=540)
            page.insert_text((40, 120), text, fontsize=30)
            if footer is not None:
                page.insert_text((40, 520), footer.format(n=n), fontsize=11)
        doc.save(path)
    return path


def make_pptx(path: Path, slides: list[Slide], *, modified: datetime | None = None, title: str = "",
              author: str = "", subject: str = "", hidden: tuple[int, ...] = ()) -> Path:
    """A 4:3 deck of title-and-bullets slides, with the properties given. `hidden` holds the numbers (from 1) of the
    slides hidden in the slide show."""
    deck = Presentation()
    for number, (heading, bullets, notes) in enumerate(slides, start=1):
        slide = deck.slides.add_slide(deck.slide_layouts[1])  # Title and Content
        slide.shapes.title.text = heading
        body = slide.placeholders[1].text_frame
        body.text = bullets[0] if bullets else ""
        for line in bullets[1:]:
            body.add_paragraph().text = line
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        if number in hidden:
            slide._element.set("show", "0")
    properties = deck.core_properties
    properties.title, properties.author, properties.subject = title, author, subject
    if modified is not None:
        properties.modified = modified
    deck.save(path)
    return path


def make_bloated_pdf(path: Path, pages: int = 6) -> Path:
    """Text pages with a picture each, every stream written uncompressed, as some older tools and scanners do."""
    ramp = np.tile(np.linspace(0, 255, 300, dtype=np.uint8), (200, 1))  # a smooth picture, 300 x 200
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            page = doc.new_page()
            lines = [f"Page {number}, line {line}: the launch moves to the second quarter" for line in range(1, 30)]
            page.insert_textbox(pymupdf.Rect(36, 36, 576, 460), "\n".join(lines), fontsize=9)
            picture = np.dstack([ramp, np.roll(ramp, 40 * number, axis=1), ramp[::-1]])
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, 300, 200, np.ascontiguousarray(picture).tobytes(), False)
            page.insert_image(pymupdf.Rect(36, 480, 336, 680), pixmap=pixmap)
        doc.save(path, expand=255)  # every stream, pictures too, written out uncompressed
    return path


def make_signed_looking_pdf(path: Path) -> Path:
    """A PDF whose form says it holds signatures, as a signed contract's does."""
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Contract", fontsize=24)
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", "<< /Fields [] /SigFlags 3 >>")
        doc.save(path, deflate=False)
    return path


def make_signed_pdf_without_flags(path: Path) -> Path:
    """A PDF with a signature field holding a signature, whose form leaves out the flag that says so."""
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Contract", fontsize=24)
        signature = doc.get_new_xref()
        doc.update_object(signature, "<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
                                     "/ByteRange [0 100 200 300] /Contents <00> >>")
        field = doc.get_new_xref()
        doc.update_object(field, f"<< /FT /Sig /T (Signature1) /V {signature} 0 R >>")
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<< /Fields [{field} 0 R] >>")
        doc.save(path, deflate=False)
    return path
