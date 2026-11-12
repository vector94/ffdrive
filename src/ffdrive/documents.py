"""Adding documents and pictures to the catalogue, one slide per page, with the pictures embedded in them.

Text files, web pages, e-books and pictures are opened by PyMuPDF; Office and OpenDocument files are first turned
into a PDF by LibreOffice. PDFs and PowerPoint decks have pipelines of their own (pdfs.py, pptx.py).
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image, UnidentifiedImageError
from xml.etree.ElementTree import ParseError

from ffdrive.catalogue import Catalogue
from ffdrive.fingerprint import phash_of
from ffdrive.kinds import IMAGE_TYPES, OFFICE_TYPES, kind_of
from ffdrive.library import page_picture
from ffdrive.models import SourceRecord
from ffdrive.package import PackageReport, build_document_package, find_package, read_report
from ffdrive.pdfs import render_page
from ffdrive.pptx import NOWHERE, find_soffice, offline_copy
from ffdrive.pieces import rebuild_pieces
from ffdrive.probe import sha256_of
from ffdrive.scan import document_details
from ffdrive.text import ocr_text

RENDER_WIDTH = 960  # 页面图片的宽度：指纹、查看，以及和录像截图比较，都用这个尺寸
PICTURE_PAGES = IMAGE_TYPES | {".cbz"}  # 每一页本身就是一张图片：文字靠 OCR 读出，不再另取嵌入图片
LIBREOFFICE_TIMEOUT_S = 600  # 一个 Office 文件转成 PDF 最多用这么久，超过就失败
# 按扩展名指定 LibreOffice 的导入过滤器：不指定时，它会把损坏的文件当成纯文本照样转换
LIBREOFFICE_FILTERS = {".docx": "MS Word 2007 XML", ".odt": "writer8", ".xlsx": "Calc MS Excel 2007 XML",
                       ".odp": "impress8"}
KINDS = ("document", "image")  # what this module adds; PDFs and decks have pipelines of their own

_DAMAGED = {"document": "cannot be read, or damaged", "image": "not a picture, or damaged"}

OPC_TYPES = {".docx", ".xlsx"}  # parts with relationships, like a deck: their outside links are in the .rels parts
ODF_TYPES = {".odt", ".odp"}  # OpenDocument: their links are xlink:href attributes in the XML parts
_TAG = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?([A-Za-z_][\w.-]*)\s[^<>]*>")  # a start tag with attributes, and its name
_HREF = re.compile(rb"""(\s[A-Za-z_][\w.-]*:href\s*=\s*)(["'])(.*?)\2""", re.S)
_OUTSIDE = re.compile(rb"\s*(?:[A-Za-z][A-Za-z0-9+.-]*:|/|\\|\.\./)")  # a scheme or drive, a root, a share, a folder up
# Where an OpenDocument link goes instead: beside the file, where nothing is. A path not starting with ../ would name a
# part inside the file, and LibreOffice takes a file naming a part it lacks as damaged.
ODF_NOWHERE = f"../{NOWHERE}".encode()


class UnreadableDocumentError(Exception):
    """按页读取的文件打不开：损坏、有密码，或者 LibreOffice 转换不了。`reason` 是给人看的原因。"""

    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class DocumentReport:
    content_id: int
    package: PackageReport
    pages: int


def process_document(path: Path, *, catalogue: Catalogue, data_dir: Path, out_dir: Path,
                     progress: Callable[[float], None] | None = None) -> DocumentReport:
    """处理一个按页读取的文件（PDF、文档、图片）：每一页进 catalogue，再写出它的包。

    同样内容的文件不管叫什么名字只处理一次，包用它第一次加入时的名字。`progress` 收到已读页数的比例。
    """
    path, data_dir, out_dir = Path(path).resolve(), Path(data_dir).resolve(), Path(out_dir).resolve()
    sha256 = sha256_of(path)
    source = catalogue.source(_add(catalogue, path, sha256, data_dir, progress))
    built = find_package(out_dir, source.path, sha256)
    package = (read_report(built, source.size_bytes) if built is not None
               else build_document_package(catalogue, source.id, out_dir))
    catalogue.set_package(source.id, package.package_dir, package.after_bytes)
    return DocumentReport(source.id, package, len(catalogue.slides_of_source(source.id)))


def add_document(catalogue: Catalogue, path: Path, *, data_dir: Path,
                 progress: Callable[[float], None] | None = None) -> list[int]:
    """把按页读取的文件逐页加入 catalogue，返回各页的幻灯片 id，按页序。

    内容已经在 catalogue 里的文件，不管叫什么名字，什么都不加。打不开或者中途出错的文件也什么都不加，并抛出
    UnreadableDocumentError 或者让它停下的那个错误。
    """
    path = Path(path).resolve()  # 存绝对路径，指向某一页的指针从哪个文件夹都能用
    return catalogue.slides_of_source(_add(catalogue, path, sha256_of(path), Path(data_dir).resolve(), progress))


def _add(catalogue: Catalogue, path: Path, sha256: str, data_dir: Path,
         progress: Callable[[float], None] | None) -> int:
    """加入一个文件的所有页并返回它的内容 id；已经加入过的内容直接返回它的 id。"""
    known = catalogue.find_source_by_sha256(sha256)
    if known is not None:
        return known
    kind = kind_of(path)
    if kind not in KINDS:
        raise ValueError(f"{path.name} is not a document or picture")
    suffix = path.suffix.lower()
    with open_document(path, data_dir=data_dir) as doc, catalogue.transaction():  # 所有页一起加入，或者一页都不加
        source_id = catalogue.add_source(kind, path, path.stat().st_size, sha256, document_details(path, kind))
        for number in range(1, doc.page_count + 1):
            page = _load_page(doc, number, path)
            picture = render_page(page, RENDER_WIDTH)
            text = ocr_text(_at_own_size(page)) if suffix in PICTURE_PAGES else page.get_text()
            catalogue.add_slide(source_id, phash_of(picture), text, page_number=number)
            if suffix in OFFICE_TYPES:  # 查看时就不必再让 LibreOffice 转换一次
                _save_png(picture, page_picture(data_dir, sha256, number))
            if kind == "document" and suffix not in PICTURE_PAGES:
                for block in _embedded_pictures(page):
                    catalogue.add_figure(source_id, number, _save_figure(block, data_dir / "figures"),
                                         block["width"], block["height"], tuple(block["bbox"]))
            if progress is not None:
                progress(number / doc.page_count)
        rebuild_pieces(catalogue, source_id)  # searchable by its words at once, dated by its name or its file's time
    return source_id


def open_document(path: Path, *, data_dir: Path) -> pymupdf.Document:
    """把按页读取的文件打开成一页一页。

    Office 文件先由 LibreOffice 在 data_dir 的工作文件夹里转成 PDF；PyMuPDF 读不了 WebP，所以 WebP 先由 Pillow
    转成 PNG；其余的由 PyMuPDF 直接打开。打不开或者有密码时抛出 UnreadableDocumentError。
    """
    suffix = path.suffix.lower()
    try:
        if suffix in OFFICE_TYPES:
            doc = pymupdf.open(stream=_converted_to_pdf(path, data_dir), filetype="pdf")
        elif suffix == ".webp":
            doc = pymupdf.open(stream=_webp_as_png(path), filetype="png")
        else:
            doc = pymupdf.open(path)
    except pymupdf.FileDataError as error:
        raise UnreadableDocumentError(path, _DAMAGED[kind_of(path)]) from error
    if doc.needs_pass:
        doc.close()
        raise UnreadableDocumentError(path, "password-protected")
    return doc


def _load_page(doc: pymupdf.Document, number: int, path: Path) -> pymupdf.Page:
    """第 `number` 页。MuPDF 打开图片时还不解码，读这一页时才发现格式不对，这时就是文件损坏了。"""
    try:
        return doc.load_page(number - 1)
    except pymupdf.mupdf.FzErrorFormat as error:
        raise UnreadableDocumentError(path, _DAMAGED[kind_of(path)]) from error


def _converted_to_pdf(path: Path, data_dir: Path) -> bytes:
    """LibreOffice 把一个 Office 文件转成的 PDF。

    每次转换用自己的文件夹和自己的 LibreOffice 用户配置，转换完整个删掉：用户正开着的 LibreOffice 如果和转换
    共用配置，转换会什么也不写就结束。
    """
    soffice = find_soffice()
    if soffice is None:
        raise UnreadableDocumentError(path, "LibreOffice is not installed")
    work = data_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="convert-", dir=work))
    try:
        source = offline_input(path, folder)
        result = subprocess.run(
            [soffice, f"-env:UserInstallation={(folder / 'profile').as_uri()}", "--headless",
             f"--infilter={LIBREOFFICE_FILTERS[path.suffix.lower()]}", "--convert-to", "pdf", "--outdir", str(folder),
             str(source)],
            capture_output=True, text=True, timeout=LIBREOFFICE_TIMEOUT_S)
        if "source file could not be loaded" in result.stderr:  # 损坏，或者有密码
            raise UnreadableDocumentError(path, "LibreOffice cannot open it: it may be damaged or password-protected")
        result.check_returncode()
        return (folder / f"{source.stem}.pdf").read_bytes()
    finally:
        shutil.rmtree(folder)


def offline_input(path: Path, folder: Path) -> Path:
    """The file LibreOffice converts: a copy in `folder` in which every link to something outside the file that could
    be loaded while it is drawn points nowhere, or the file itself when it links to nothing such. LibreOffice fetches
    linked pictures while it draws, and ffdrive never touches the network (N2.1). The file itself is never changed."""
    suffix = path.suffix.lower()
    copy = folder / f"document{suffix}"  # a plain name: the PDF LibreOffice writes is named after it
    try:
        if suffix in OPC_TYPES and offline_copy(path, copy):
            return copy
        if suffix in ODF_TYPES and _offline_odf_copy(path, copy):
            return copy
    except zipfile.BadZipFile:  # not a zip at all, so it links to nothing: LibreOffice cannot open it, and says so
        return path
    except (zlib.error, ParseError) as error:  # its links cannot be read, so they cannot be cut: never converted
        raise UnreadableDocumentError(path, _DAMAGED["document"]) from error
    return path


def _offline_odf_copy(document: Path, dest: Path) -> bool:
    """Write a copy of an OpenDocument file to `dest` in which every link that could be loaded while it is drawn (a
    picture, an object, a section or a table from elsewhere) points nowhere. A link counts when it names a scheme or a
    drive, a root, a share or a folder above the file; the file's own parts are named from inside it. Hyperlinks (the
    elements named a), followed only when clicked, stay. Everything else is kept byte for byte. False, and nothing
    written, when it links to nothing that could be loaded."""
    def rewrite(tag: re.Match) -> bytes:
        if tag.group(1) == b"a":
            return tag.group(0)
        return _HREF.sub(lambda href: href.group(1) + href.group(2) + ODF_NOWHERE + href.group(2)
                         if _OUTSIDE.match(href.group(3)) else href.group(0), tag.group(0))

    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(document) as source:
        for item in source.infolist():
            if not item.filename.endswith(".xml") or item.file_size > 64 << 20:
                continue
            xml = source.read(item)
            if b"href" in xml and (new := _TAG.sub(rewrite, xml)) != xml:
                changed[item.filename] = new
        if not changed:
            return False
        with zipfile.ZipFile(dest, "w") as copy:
            for item in source.infolist():  # mimetype first and stored, as OpenDocument wants: kept as it was
                copy.writestr(item, changed.get(item.filename) or source.read(item))
    return True


def _webp_as_png(path: Path) -> bytes:
    """一张 WebP 图片无损转成的 PNG。"""
    out = io.BytesIO()
    try:
        with Image.open(path) as image:
            image.save(out, format="PNG")
    except UnidentifiedImageError as error:
        raise UnreadableDocumentError(path, _DAMAGED["image"]) from error
    return out.getvalue()


def _at_own_size(page: pymupdf.Page) -> np.ndarray:
    """图片页按图片本身的像素宽度画出来，OCR 才能看清小字。"""
    return render_page(page, max(info["width"] for info in page.get_image_info()))


def _embedded_pictures(page: pymupdf.Page) -> list[dict]:
    """页面上嵌入的图片：每张带着原始字节（image）、格式（ext）、像素尺寸和页面上的位置（bbox）。"""
    blocks = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
    return [block for block in blocks if block["type"] == 1]


def _save_figure(block: dict, folder: Path) -> Path:
    """把一张嵌入图片按原来的格式存下来，文件名是它内容的 SHA-256，所以同样的图片只存一份。"""
    path = folder / f"{hashlib.sha256(block['image']).hexdigest()}.{block['ext']}"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(block["image"])
    return path


def page_picture_of(source: SourceRecord, page_number: int, data_dir: Path) -> Path:
    """一页的图片，第一次要用时画出来，存在 data/pages 里。Office 文件转换一次，就把所有页都画出来。"""
    cached = page_picture(data_dir, source.sha256, page_number)
    if cached.exists():
        return cached
    with open_document(source.path, data_dir=data_dir) as doc:
        office = source.path.suffix.lower() in OFFICE_TYPES
        for number in range(1, doc.page_count + 1) if office else [page_number]:
            _save_png(render_page(_load_page(doc, number, source.path), RENDER_WIDTH),
                      page_picture(data_dir, source.sha256, number))
    return cached


def _save_png(picture: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cv2.imencode(".png", picture)[1].tobytes())
