import base64
import random
import shutil
from pathlib import Path

import pikepdf
import pymupdf
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from samples import _soffice

WORDS = ("radio unit baseband antenna cabinet power cooling fibre install check test site report rollout "
         "schedule budget safety procedure torque cable label alarm field engineer customer handover").split()


def prose(seed: int, size: int) -> str:
    """Paragraphs of plain English-like text, about `size` characters, the same for the same seed."""
    rng = random.Random(seed)
    paragraphs, length = [], 0
    while length < size:
        words = [rng.choice(WORDS) for _ in range(rng.randint(40, 90))]
        paragraph = " ".join(words).capitalize() + "."
        paragraphs.append(paragraph)
        length += len(paragraph) + 2
    return "\n\n".join(paragraphs)


def picture(path: Path, seed: int) -> Path:
    """A noisy picture of about 60 KB, which does not compress away."""
    rng = random.Random(seed)
    Image.frombytes("RGB", (160, 128), bytes(rng.randrange(256) for _ in range(160 * 128 * 3))).save(path)
    return path


def chapters(names: list[str], seeds: list[int], size: int = 7000) -> list[tuple[str, str]]:
    return [(name, prose(seed, size)) for name, seed in zip(names, seeds)]


def markdown(path: Path, parts: list[tuple[str, str]]) -> Path:
    path.write_text("".join(f"# {title}\n\n{text}\n\n" for title, text in parts), encoding="utf-8")
    return path


def html(path: Path, parts: list[tuple[str, str]], pictures: dict[int, Path] | None = None) -> Path:
    body = []
    for n, (title, text) in enumerate(parts):
        body.append(f"<h1>{title}</h1>\n")
        body += [f"<p>{paragraph}</p>\n" for paragraph in text.split("\n\n")]
        if pictures and n in pictures:  # inside the page, so a conversion embeds it rather than links it
            data = base64.b64encode(pictures[n].read_bytes()).decode()
            body.append(f'<p><img src="data:image/png;base64,{data}" width="160" height="128"></p>\n')
    path.write_text("<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>Manual</title></head><body>\n"
                    + "".join(body) + "</body></html>\n", encoding="utf-8")
    return path


def converted(source: Path, target_type: str, dest: Path, work: Path) -> Path:
    """A LibreOffice conversion of `source`, such as an HTML page to a .docx."""
    out = work / f"out-{source.stem}-{target_type.split(':')[0]}"
    out.mkdir(parents=True, exist_ok=True)
    _soffice(work, "--convert-to", target_type, "--outdir", out, source)
    made = next(out.iterdir())
    shutil.move(made, dest)
    return dest


def deck(path: Path, slides: list[tuple[str, Path]]) -> Path:
    """A deck with one titled slide per entry, each showing its picture."""
    presentation = Presentation()
    for title, image in slides:
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = title
        slide.shapes.add_picture(str(image), Inches(1), Inches(2), Inches(4), Inches(3.2))
    presentation.save(path)
    return path


def pdf(path: Path, pages: list[tuple[str, Path]], bookmarks: list[tuple[str, int]]) -> Path:
    """A PDF with one page per entry, each showing its title and picture, and top-level bookmarks."""
    with pymupdf.open() as doc:
        for title, image in pages:
            page = doc.new_page(width=595, height=842)
            page.insert_text((60, 80), title, fontsize=20)
            page.insert_image(pymupdf.Rect(60, 120, 380, 376), filename=str(image))
        doc.set_toc([[1, title, page] for title, page in bookmarks])
        doc.save(path, deflate=True)  # compressed as a copy keeps it, so copied pages keep their bytes
    return path


def pdf_with_pages(path: Path, source: Path, keep: list[int], extra: list[tuple[str, Path]],
                   bookmarks: list[tuple[str, int]]) -> Path:
    """A PDF holding some of `source`'s pages as they are (the same streams) and some new pages."""
    fresh = path.with_name(path.stem + "-new.pdf")
    pdf(fresh, extra, [])
    with pikepdf.open(source) as old, pikepdf.open(fresh) as new, pikepdf.new() as out:
        out.pages.extend(old.pages[n] for n in keep)
        out.pages.extend(new.pages)
        with out.open_outline() as outline:
            for title, page in bookmarks:
                outline.root.append(pikepdf.OutlineItem(title, page - 1))
        out.save(path)
    fresh.unlink()
    return path
