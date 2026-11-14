from __future__ import annotations

import posixpath
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

from ffdrive.extraction.chapters import CannotSplit, Draft, Split, cuts, deflated, made

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
DRAW = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
XLINK = "http://www.w3.org/1999/xlink"
OTHER_PARTS = ("parts", "Parts no chapter holds")


@dataclass
class _Child:
    """One child element of the body: a paragraph, a table, a heading, a slide."""

    start: int  # where its start tag begins, in bytes
    name: str  # "namespace local"
    attrs: dict[str, str]
    style: str | None = None  # a Word paragraph's style
    outline: str | None = None  # a Word paragraph's own outline level
    words: list[str] = field(default_factory=list)
    refs: set[str] = field(default_factory=set)  # relationship ids and links to other parts in it


def split_package(path: Path) -> Split:
    """An Office or OpenDocument package in chapters and units. Every part of the zip is a unit by itself, except
    the body (word/document.xml, content.xml), which is cut into byte ranges at its chapters; the pictures and
    other parts a chapter uses belong to it. Putting the parts back gives every part byte for byte."""
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as error:
        raise CannotSplit(f"it is not a zip package: {error}") from None
    with archive:
        names = archive.namelist()
        suffix = path.suffix.lower()
        if suffix == ".docx":
            return _docx(archive, names)
        if suffix == ".odt":
            return _odf(archive, names, (OFFICE + " document-content", OFFICE + " body", OFFICE + " text"))
        if suffix == ".odp":
            return _odf(archive, names, (OFFICE + " document-content", OFFICE + " body", OFFICE + " presentation"))
        return _pptx(archive, names)


def _children(data: bytes, container: tuple[str, ...]) -> tuple[list[_Child], int]:
    """The direct children of the element at `container` (a path of names from the root), and where the
    container's end tag begins. Positions are byte offsets, from the parser."""
    parser = expat.ParserCreate(namespace_separator=" ")
    on_path, names = [True], []
    children: list[_Child] = []
    state = {"open": False, "tail": None}
    depth_of_child = len(container)

    def start(name, attrs):
        depth = len(names)
        on_path.append(on_path[-1] and depth < depth_of_child and name == container[depth])
        if on_path[-2] and depth == depth_of_child:
            children.append(_Child(parser.CurrentByteIndex, name, attrs))
            state["open"] = True
        elif state["open"]:
            child = children[-1]
            child.refs |= {value for key, value in attrs.items() if key.startswith(R + " ") or key == XLINK + " href"}
            if depth == depth_of_child + 2 and names[-1] == W + " pPr":
                if name == W + " pStyle":
                    child.style = attrs.get(W + " val")
                elif name == W + " outlineLvl":
                    child.outline = attrs.get(W + " val")
        names.append(name)

    def end(name):
        names.pop()
        was_on = on_path.pop()
        depth = len(names)
        if depth == depth_of_child:
            state["open"] = False
        elif was_on and depth == depth_of_child - 1:
            state["tail"] = parser.CurrentByteIndex

    def chars(text):
        if state["open"]:
            children[-1].words.append(text)

    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, chars
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise CannotSplit(f"its body cannot be read: {error}") from None
    if state["tail"] is None:
        raise CannotSplit("its body is not where the format puts it")
    return children, state["tail"]


def _words(child: _Child) -> str:
    return " ".join("".join(child.words).split())[:200]


def _body(name: str, data: bytes, children: list[_Child], tail: int, starts_chapter, title_of, titled: list,
          drafts: list) -> dict[str, int]:
    """Cut a body part into units at its chapters, and say which chapter refers to each other part."""
    other = len(titled)
    titled.append(OTHER_PARTS)
    if not children:
        drafts.append(Draft(other, "range", name, 0, len(data), data, deflated(data)))
        return {}
    drafts.append(Draft(other, "range", name, 0, children[0].start, data[:children[0].start],
                        deflated(data[:children[0].start])))
    groups: list[tuple[int, list[_Child]]] = []
    for child in children:
        if starts_chapter(child) or not groups:
            titled.append(("chapter", title_of(child)) if starts_chapter(child) else
                          ("chapter", "Before the first heading"))
            groups.append((len(titled) - 1, []))
        groups[-1][1].append(child)
    chunked = len(groups) == 1 and not starts_chapter(children[0])  # no headings at all: chunks are the chapters
    referred: dict[str, int] = {}
    for at, (chapter, members) in enumerate(groups):
        start = members[0].start
        end = groups[at + 1][1][0].start if at + 1 < len(groups) else tail
        for ref in (ref for child in members for ref in child.refs):
            referred.setdefault(ref, chapter)
        for a, b in cuts(data, start, end, (child.start for child in members)):
            if chunked:
                titled.append(("chunk", f"Part {len(titled) - chapter}"))
                mine = len(titled) - 1
            else:
                mine = chapter
            drafts.append(Draft(mine, "range", name, a, b, data[a:b], deflated(data[a:b])))
    drafts.append(Draft(other, "range", name, tail, len(data), data[tail:], deflated(data[tail:])))
    return referred


def _docx(archive: zipfile.ZipFile, names: list[str]) -> Split:
    body_name = "word/document.xml"
    if body_name not in names:
        raise CannotSplit("it has no word/document.xml")
    headings = _heading_styles(archive.read("word/styles.xml")) if "word/styles.xml" in names else set()
    data = archive.read(body_name)
    children, tail = _children(data, (W + " document", W + " body"))
    if children and children[-1].name == W + " sectPr":  # the page setup closes the body: it belongs to no chapter
        tail = children.pop().start

    def starts(child: _Child) -> bool:
        return child.name == W + " p" and (child.style in headings or child.outline == "0")

    titled, drafts = [], []
    referred = _body(body_name, data, children, tail, starts, _words, titled, drafts)
    targets = _relationships(archive, "word/_rels/document.xml.rels", "word")
    owner = {targets[ref]: chapter for ref, chapter in referred.items() if ref in targets}
    return _with_parts(archive, names, body_name, owner, titled, drafts)


def _heading_styles(styles: bytes) -> set[str]:
    """The paragraph styles that make a top-level heading: named heading 1, or at outline level 0."""
    found = set()
    for style in ET.fromstring(styles).iter(f"{{{W}}}style"):
        name = style.find(f"{{{W}}}name")
        level = style.find(f"{{{W}}}pPr/{{{W}}}outlineLvl")
        if (name is not None and (name.get(f"{{{W}}}val") or "").lower() == "heading 1") or \
                (level is not None and level.get(f"{{{W}}}val") == "0"):
            found.add(style.get(f"{{{W}}}styleId"))
    return found


def _odf(archive: zipfile.ZipFile, names: list[str], container: tuple[str, ...]) -> Split:
    body_name = "content.xml"
    if body_name not in names:
        raise CannotSplit("it has no content.xml")
    data = archive.read(body_name)
    children, tail = _children(data, container)
    slides = container[-1] == OFFICE + " presentation"
    headings = set() if slides else _odf_heading_styles(data, archive.read("styles.xml") if "styles.xml" in names
                                                        else b"")

    def starts(child: _Child) -> bool:
        if slides:
            return child.name == DRAW + " page"
        if child.name == TEXT + " h":
            return child.attrs.get(TEXT + " outline-level", "1") == "1"
        return child.name == TEXT + " p" and child.attrs.get(TEXT + " style-name") in headings

    def title(child: _Child) -> str:
        return child.attrs.get(DRAW + " name", "") if slides else _words(child)

    titled, drafts = [], []
    referred = _body(body_name, data, children, tail, starts, title, titled, drafts)
    if slides:
        titled[:] = [("slide", words) if kind == "chapter" and words != "Before the first heading" else (kind, words)
                     for kind, words in titled]
    owner = {posixpath.normpath(ref): chapter for ref, chapter in referred.items() if not ref.startswith(("#", "/"))}
    return _with_parts(archive, names, body_name, owner, titled, drafts)


def _odf_heading_styles(content: bytes, styles: bytes) -> set[str]:
    """The paragraph styles that make a top-level heading: Heading 1 or a style at outline level 1, and the styles
    based on one, such as the automatic style a paragraph imported from a web page's h1 carries."""
    style = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
    parent: dict[str, str | None] = {}
    level_one: set[str] = set()
    for data in (styles, content):
        if not data:
            continue
        for element in ET.fromstring(data).iter(f"{{{style}}}style"):
            name = element.get(f"{{{style}}}name")
            parent[name] = element.get(f"{{{style}}}parent-style-name")
            if element.get(f"{{{style}}}default-outline-level") == "1" or \
                    (element.get(f"{{{style}}}display-name") or name) in ("Heading 1", "Heading_20_1"):
                level_one.add(name)
    found = set()
    for name in parent:
        seen, at = set(), name
        while at is not None and at not in seen:
            if at in level_one:
                found.add(name)
                break
            seen.add(at)
            at = parent.get(at)
    return found


def _pptx(archive: zipfile.ZipFile, names: list[str]) -> Split:
    """A deck: each section a chapter, or each slide when it has no sections. A slide brings its notes, its
    pictures and its media."""
    if "ppt/presentation.xml" not in names:
        raise CannotSplit("it has no ppt/presentation.xml")
    root = ET.fromstring(archive.read("ppt/presentation.xml"))
    slide_of = _relationships(archive, "ppt/_rels/presentation.xml.rels", "ppt")
    order = [(sld.get("id"), slide_of[sld.get(f"{{{R}}}id")]) for sld in root.iter(f"{{{P}}}sldId")]
    sections = [(section.get("name") or "Untitled section", [one.get("id") for one in section.iter(f"{{{P14}}}sldId")])
                for section in root.iter(f"{{{P14}}}section")]
    titled: list[tuple[str, str]] = []
    owner: dict[str, int] = {}
    if sections:
        part_of = dict(order)
        for name, ids in sections:
            titled.append(("section", name))
            for slide_id in ids:
                if slide_id in part_of:
                    _claim(archive, part_of[slide_id], len(titled) - 1, owner)
    for number, (_, part) in enumerate(order, start=1):
        if part not in owner:
            titled.append(("slide", f"Slide {number}"))
            _claim(archive, part, len(titled) - 1, owner)
    titled.append(OTHER_PARTS)
    return _with_parts(archive, names, None, owner, titled, [])


def _claim(archive: zipfile.ZipFile, slide: str, chapter: int, owner: dict[str, int]) -> None:
    """A slide, its relationships, its notes and the pictures and media it shows belong to its chapter; the layout
    and master it is drawn on belong to every slide, so to none."""
    owner.setdefault(slide, chapter)
    rels = _rels_name(slide)
    owner.setdefault(rels, chapter)
    for target, kind in _relationships(archive, rels, posixpath.dirname(slide), kinds=True).items():
        if kind.rsplit("/", 1)[-1] in ("image", "media", "video", "audio", "oleObject", "chart", "notesSlide"):
            owner.setdefault(target, chapter)
            if kind.endswith("/notesSlide"):
                owner.setdefault(_rels_name(target), chapter)


def _rels_name(part: str) -> str:
    folder, name = posixpath.split(part)
    return posixpath.join(folder, "_rels", name + ".rels")


def _relationships(archive: zipfile.ZipFile, rels: str, folder: str, kinds: bool = False) -> dict[str, str]:
    """A relationships part as id to target part (with kinds: target part to relationship type); external
    targets are left out."""
    if rels not in archive.namelist():
        return {}
    found = {}
    for rel in ET.fromstring(archive.read(rels)).iter(f"{{{PACKAGE_RELS}}}Relationship"):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        if kinds:
            found[target] = rel.get("Type", "")
        else:
            found[rel.get("Id")] = target
    return found


def _with_parts(archive: zipfile.ZipFile, names: list[str], body_name: str | None, owner: dict[str, int],
                titled: list[tuple[str, str]], body_drafts: list[Draft]) -> Split:
    """Every part in the package's order; the body's ranges where the body stands."""
    if OTHER_PARTS not in titled:
        titled.append(OTHER_PARTS)
    other = titled.index(OTHER_PARTS)
    drafts = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        if info.filename == body_name:
            drafts += body_drafts
            continue
        drafts.append(Draft(owner.get(info.filename, other), "part", info.filename, None, None,
                            archive.read(info.filename), info.compress_size))
    return made("zip", titled, drafts)
