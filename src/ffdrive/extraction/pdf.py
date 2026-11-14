from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pikepdf

from ffdrive.extraction.chapters import MIN_SHARED, CannotSplit, Draft, Split, made

UNIT_KEY, FILTER_KEY, PARMS_KEY = "/FFPCUnit", "/FFPCFilter", "/FFPCDecodeParms"  # in a flag file's skeleton
_RESOURCES = ("/XObject", "/Font", "/Pattern", "/Shading", "/ExtGState", "/ColorSpace", "/Properties")


def split_pdf(path: Path) -> Split:
    """A PDF in chapters, at its top-level bookmarks, or one per page when it has none; its units are its streams
    of at least MIN_SHARED bytes as stored (page contents, pictures, fonts), each in the chapter of the first page
    that uses it. Smaller streams and the objects around them stay in the flag file's skeleton."""
    try:
        pdf = pikepdf.open(path)
    except pikepdf.PikepdfError as error:
        raise CannotSplit(f"it cannot be read as a PDF: {error}") from None
    with pdf:
        pages = list(pdf.pages)
        starts = _bookmarks(pdf, {page.obj.objgen: n for n, page in enumerate(pages)})
        if starts:
            titled = [("chapter", "Before the first bookmark")] + [("chapter", title) for _, title in starts]
            first_pages = [0] + [first for first, _ in starts]
            chapter_of_page = [max(i for i, first in enumerate(first_pages) if first <= n) for n in range(len(pages))]
        else:
            titled = [("page", f"Page {n}") for n in range(1, len(pages) + 1)]
            chapter_of_page = list(range(len(pages)))
        titled.append(("parts", "Parts no page holds"))
        owner: dict[tuple[int, int], int] = {}
        for n, page in enumerate(pages):
            for objgen in _streams_of(page.obj):
                owner.setdefault(objgen, chapter_of_page[n])
        drafts = []
        for obj in _streams(pdf):
            raw = obj.read_raw_bytes()
            if len(raw) >= MIN_SHARED:
                drafts.append(Draft(owner.get(obj.objgen, len(titled) - 1), "stream",
                                    f"{obj.objgen[0]} {obj.objgen[1]}", None, None, raw))
    return made("pdf", titled, drafts)


def _streams(pdf: pikepdf.Pdf) -> list[pikepdf.Stream]:
    """The PDF's content and resource streams, in object order. Its other objects may be a bare number (such as a
    stream's length) or null, which pikepdf hands back as a plain Python value with no object number; object streams
    (/ObjStm) and cross-reference streams (/XRef) are structural containers that QPDF rewrites on save."""
    return sorted(
        (obj for obj in pdf.objects
         if isinstance(obj, pikepdf.Stream) and obj.objgen != (0, 0) and obj.get("/Type") not in ("/ObjStm", "/XRef")),
        key=lambda obj: obj.objgen,
    )


def skeleton(path: Path, shared: set[str]) -> tuple[bytes, list[str]]:
    """The PDF with the data of each shared stream taken out: the stream keeps its dictionary and a mark naming
    the unit, its filters kept aside so the empty stream is valid. Returns the skeleton and the units taken out,
    in order."""
    taken = []
    with pikepdf.open(path) as pdf:
        for obj in _streams(pdf):
            raw = obj.read_raw_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if len(raw) < MIN_SHARED or sha not in shared:
                continue
            for key, aside in (("/Filter", FILTER_KEY), ("/DecodeParms", PARMS_KEY)):
                if key in obj:
                    obj[aside] = obj[key]
                    del obj[key]
            obj[UNIT_KEY] = pikepdf.String(sha)
            obj.write(b"")
            taken.append(sha)
        out = io.BytesIO()
        pdf.save(out, compress_streams=False, stream_decode_level=pikepdf.StreamDecodeLevel.none,
                 object_stream_mode=pikepdf.ObjectStreamMode.preserve)
    return out.getvalue(), taken


def _streams_of(page: pikepdf.Dictionary) -> list[tuple[int, int]]:
    """The streams a page draws with: its contents and, through its resources, its pictures, forms and fonts."""
    found: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()

    def visit(obj, depth: int) -> None:
        if depth > 12 or not isinstance(obj, pikepdf.Object):  # numbers and names come back as Python values
            return
        if obj.is_indirect:
            if obj.objgen in seen:
                return
            seen.add(obj.objgen)
            if isinstance(obj, pikepdf.Stream):
                found.append(obj.objgen)
        if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
            for key in obj.keys():
                if key not in ("/Parent", "/P"):
                    visit(obj[key], depth + 1)
        elif isinstance(obj, pikepdf.Array):
            for item in obj:
                visit(item, depth + 1)

    if "/Contents" in page:
        visit(page.Contents, 0)
    if "/Resources" in page:
        resources = page.Resources
        for key in _RESOURCES:
            if key in resources:
                visit(resources[key], 0)
    return found


def _bookmarks(pdf: pikepdf.Pdf, page_index: dict[tuple[int, int], int]) -> list[tuple[int, str]]:
    """Each top-level bookmark's first page and title, by page; those that lead to no page are left out."""
    found = []
    with pdf.open_outline() as outline:
        for item in outline.root:
            target = item.destination
            if target is None and item.action is not None and item.action.get("/S") == "/GoTo":
                target = item.action.get("/D")
            page = _page_of(pdf, target, page_index)
            if page is not None:
                found.append((page, item.title or "Untitled bookmark"))
    found.sort(key=lambda pair: pair[0])
    return [pair for n, pair in enumerate(found) if n == 0 or pair[0] != found[n - 1][0]]


def _page_of(pdf: pikepdf.Pdf, target, page_index: dict[tuple[int, int], int]) -> int | None:
    if isinstance(target, (pikepdf.Name, pikepdf.String)):
        target = _named(pdf, target)
    if isinstance(target, pikepdf.Dictionary) and "/D" in target:
        target = target.D
    if isinstance(target, pikepdf.Array) and len(target):
        first = target[0]
        if isinstance(first, pikepdf.Dictionary):
            return page_index.get(first.objgen)
        if isinstance(first, int):
            return int(first)
    return None


def _named(pdf: pikepdf.Pdf, name):
    if isinstance(name, pikepdf.Name) and "/Dests" in pdf.Root:
        return pdf.Root.Dests.get(name)
    names = pdf.Root.get("/Names")
    if names is not None and "/Dests" in names:
        tree = pikepdf.NameTree(names.Dests)
        key = str(name)
        return tree[key] if key in tree else None
    return None
