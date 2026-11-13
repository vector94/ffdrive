"""A smaller copy of a PDF that loses nothing: the same pages, with the same text and the same pictures.

The copy is the same document written more compactly: its streams compressed and its objects packed, with qpdf when it
is installed, else with PyMuPDF. Nothing is resampled, recoloured or dropped. Every page of the copy is then compared
with the original's, its text and its picture, and the copy is kept only when all of them match and the whole package
(the copy, manifest.json and content.md) is smaller than the PDF. A signed PDF is never rewritten: a rewrite would
break its signatures. The PDF itself is never changed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.processing.package import PackageReport, find_package, package_folder, read_report, size_of
from ffdrive.core.readable import size

QPDF_TIMEOUT_S = 600
CHECK_WIDTH = 200  # pixels: each page of the copy and of the original is drawn this wide and compared
_SIGNATURES_EXIST = 1  # the SignaturesExist bit of a PDF form's SigFlags


def shrink_pdf(catalogue: Catalogue, content_id: int, out_dir: Path,
               progress: Callable[[float], None] | None = None) -> PackageReport | None:
    """Make the PDF's smaller copy in out_dir/<stem>.ffdrive and return its report, or None when it is kept as it is.

    It is kept as it is when it is signed, when the copy cannot be made or differs from it on any page, or when the
    package would not be smaller; the processing log says which, and no folder is left behind. A copy made before is
    kept.
    """
    src = catalogue.source(content_id)
    made = find_package(out_dir, src.path, src.sha256)
    if made is not None:
        report = read_report(made, src.size_bytes)
        catalogue.set_package(content_id, made, report.after_bytes, level="pdf")
        return report
    log = partial(catalogue.log, content_id, uuid.uuid4().hex, "package")
    with pymupdf.open(src.path) as doc:
        if _signed(doc):
            log("kept as it is", "Kept as it is: the PDF is signed, and rewriting it would break its signatures",
                {"reason": "signed"})
            return None
    package_dir = package_folder(out_dir, src.path, src.sha256)
    building = out_dir / f".{package_dir.name}.building"  # put in place only when complete and smaller
    if building.exists():
        shutil.rmtree(building)
    building.mkdir(parents=True)
    try:
        copy = building / src.path.name
        try:
            tool = _rewrite(src.path, copy)
            difference, texts = _compare(src.path, copy, progress)
        except Exception as error:  # a PDF the tools cannot rewrite or draw: its pages are read, it stays as it is
            log("kept as it is", "Kept as it is: its smaller copy could not be made",
                {"reason": "could not be made", "error": f"{type(error).__name__}: {error}"})
            return None
        if difference is not None:
            log("kept as it is", f"Kept as it is: the rewritten copy did not match the PDF ({difference})",
                {"reason": "differs", "difference": difference, "tool": tool})
            return None
        manifest = {"level": "pdf", "tool": tool,
                    "source": {"name": src.path.name, "path": str(src.path), "size_bytes": src.size_bytes,
                               "sha256": src.sha256, "pages": len(texts)},
                    "pdf": copy.name, "verified": {"pages": len(texts), "text": True, "pictures": True}}
        (building / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (building / "content.md").write_text(_content(src.path, src.size_bytes, texts), encoding="utf-8")
        after = size_of(building)
        if after >= src.size_bytes:
            log("kept as it is", f"Kept as it is: rewriting it would not make it smaller ({size(src.size_bytes)} "
                f"as it is, {size(after)} as a package)",
                {"reason": "not smaller", "before_bytes": src.size_bytes, "after_bytes": after, "tool": tool})
            return None
        if package_dir.exists():  # package_folder only gives a folder that holds this same PDF's package
            shutil.rmtree(package_dir)
        building.rename(package_dir)
        catalogue.set_package(content_id, package_dir, after, level="pdf")
        log("smaller", f"Rewrote the PDF more compactly with {tool}: {size(src.size_bytes)} → {size(after)} "
            f"({1 - after / src.size_bytes:.0%} saved); every page has the same text and picture",
            {"before_bytes": src.size_bytes, "after_bytes": after, "tool": tool, "pages": len(texts)})
        return PackageReport(package_dir, src.size_bytes, after)
    finally:
        if building.exists():
            shutil.rmtree(building)


def _signed(doc: pymupdf.Document) -> bool:
    """Whether the PDF holds a signature: its form says so, or a signature's /ByteRange is in it, which every
    signature has, whatever the form says."""
    flags = doc.get_sigflags()
    if flags > 0 and flags & _SIGNATURES_EXIST:
        return True
    for xref in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(xref, "ByteRange")[0] != "null":
                return True
        except (RuntimeError, ValueError):  # a free or damaged object: no signature there
            continue
    return False


def _rewrite(source: Path, dest: Path) -> str:
    """Write the PDF again more compactly, losing nothing, and say which tool did it: qpdf, else PyMuPDF."""
    qpdf = shutil.which("qpdf")
    if qpdf is not None:
        try:
            done = subprocess.run([qpdf, "--stream-data=compress", "--object-streams=generate", "--recompress-flate",
                                   "--compression-level=9", str(source), str(dest)],
                                  capture_output=True, timeout=QPDF_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            done = None
        if done in (0, 3) and dest.is_file():  # 3: written, with warnings about the original
            return "qpdf"
        dest.unlink(missing_ok=True)
    with pymupdf.open(source) as doc:
        doc.save(dest, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, use_objstms=1)
    return "pymupdf"


def _compare(original: Path, copy: Path,
             progress: Callable[[float], None] | None) -> tuple[str | None, list[str]]:
    """How the copy differs from the original, or None when every page has the same text and picture; and, when
    none differs, each page's text."""
    with pymupdf.open(original) as before, pymupdf.open(copy) as after:
        if before.page_count != after.page_count:
            return f"it has {after.page_count} pages instead of {before.page_count}", []
        texts = []
        for number, (page, other) in enumerate(zip(before, after), start=1):
            text = page.get_text()
            if other.get_text() != text:
                return f"page {number}'s text differs", []
            if _picture(page) != _picture(other):
                return f"page {number} looks different", []
            texts.append(text)
            if progress is not None:
                progress(number / before.page_count)
        return None, texts


def _picture(page: pymupdf.Page) -> bytes:
    zoom = CHECK_WIDTH / page.rect.width if page.rect.width else 1.0
    return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).samples


def _content(pdf: Path, size_bytes: int, texts: list[str]) -> str:
    """content.md: the PDF's text, page by page, to read or search without opening the PDF."""
    lines = [f"# {pdf.name}", "", f"- Pages: {len(texts)}", f"- Original: {pdf} ({size(size_bytes)})",
             f"- Smaller copy: {pdf.name} in this folder, the same pages written more compactly", ""]
    for number, text in enumerate(texts, start=1):
        lines += [f"## Page {number}", ""]
        body = [("\\" + line if line.lstrip().startswith("#") else line) for line in text.strip().splitlines()]
        lines += (body or ["(no text on this page)"]) + [""]
    return "\n".join(lines)
