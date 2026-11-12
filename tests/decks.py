"""Small PDFs and PowerPoint decks made for the tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pymupdf
from pptx import Presentation

# A slide: its title, its bullet points and its speaker notes ("" for none).
Slide = tuple[str, list[str], str]


def make_pdf_with_meta(path: Path, *, mod_date: str | None = None, creation_date: str | None = None,
                       subject: str | None = None, pages: tuple[str, ...] = ("Roadmap",)) -> Path:
    """A PDF with one line of text per page and only the dates and subject given in its properties."""
    with pymupdf.open() as doc:
        for text in pages:
            doc.new_page().insert_text((72, 72), text, fontsize=24)
        doc.set_metadata({"modDate": mod_date or "", "creationDate": creation_date or "", "subject": subject or ""})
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
