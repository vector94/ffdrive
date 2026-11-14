"""Versions of one document, what changed between two of them slide by slide, and what else a file is related to.

Versions are found from names and properties alone, never guessed from dates. Files with the same document number,
or with the same name once revision and copy marks are taken out ("Architecture Rev B.pdf", "Architecture_rev_C
(1).pdf"), hold versions of one document, ordered by their explicit revisions: A < B, 1 < 1.1 < 2, R1A < R1B < R2A,
PA1 < PA2 < A. A file without a revision is left out of the order, and a name too common to tell documents apart, such
as "Slides v2.pdf", links nothing.

The slides of two versions are paired by picture and words, never by page number, so inserted, removed and moved
slides are found. Pairing uses the rules recordings are matched with (match.py) and then pairs each changed slide
with its counterpart, such as a slide whose chip X9 became X10. Words are compared without each file's template:
the lines repeated on most of its slides once their numbers are set aside, such as "Ericsson Internal | Page 4", so
a page number never reads as a changed number and a shared footer never pairs two different slides.

Comparing slides needs the word and picture helpers, which load OpenCV; they are imported where they are used, so the
scanner, which links versions after each scan, stays light.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Literal

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import PRESENT_STATES, FileRow, SlideRecord
from ffdrive.storage.scan import _REVISION, doc_number_from_name_or_meta, revision_from_name

DOCUMENT_KINDS = ("pdf", "pptx")
UNCHANGED_DISTANCE = 4  # fingerprint bits: the same words drawn this close are the same slide, unchanged
COUNTERPART_SHARE = 0.5  # share of words in common that makes a slide the changed counterpart of another
COUNTERPART_DISTANCE = 14  # fingerprint bits: for slides with almost no words, the picture alone pairs them
SHARED_DISTANCE = 6  # fingerprint bits: a slide this close, with the same words, is the same slide in another file
TEMPLATE_SHARE = 0.6  # a line on this share of a file's slides is its template: a footer, a header, a page number
MIN_TEMPLATE_SLIDES = 3  # with fewer slides, no line can be told apart as template
GENERIC_NAMES = {"agenda", "copy", "deck", "doc", "document", "draft", "file", "final", "meeting", "minutes", "new",
                 "notes", "presentation", "report", "slide deck", "slides", "untitled"}

_COPY_MARKS = re.compile(
    r"^\s*copy of\s+|\s*\(\d+\)\s*$|[\s_-]+(?:copy|final|latest|updated)(?:[\s_-]*\d+)?\s*$",
    re.IGNORECASE,
)
_SEPARATORS = re.compile(r"[\s._-]+")
_WORD = re.compile(r"[a-z0-9]+")
_DIGITS = re.compile(r"\d+")
_NUMBER_REVISION = re.compile(r"\d+(?:\.\d+)*")
_R_STATE = re.compile(r"R(\d+)([A-Z]{1,2})")
_PRELIMINARY = re.compile(r"P([A-Z])(\d+)")
_LETTERS = re.compile(r"([A-Z]{1,2})(\d*)")

Change = Literal["unchanged", "changed", "added", "removed"]
Token = tuple[Literal["same", "removed", "added"], str, bool]  # what happened to a word, the word, and whether it is a
                                                               # number, so a changed number stands out


@dataclass(frozen=True)
class SlideDiffEntry:
    change: Change
    older_slide_id: int | None
    older_page: int | None
    newer_slide_id: int | None
    newer_page: int | None
    word_tokens: list[Token] = field(default_factory=list)  # the newer slide's words, with the older's left out


@dataclass(frozen=True)
class VersionRef:
    content_id: int
    name: str
    kind: str
    revision: str | None
    slides: int  # slides read from it; 0 for a file only scanned, which cannot be compared slide by slide


@dataclass(frozen=True)
class ShownIn:
    """A recording that shows a document's slides, or a document whose slides a recording shows."""

    content_id: int
    name: str
    kind: str
    first_start_s: float  # when the recording first shows one of them
    slides: int  # how many different slides


@dataclass(frozen=True)
class SharedWith:
    """Another file that holds some of the same slides."""

    content_id: int
    name: str
    kind: str
    slides: int  # how many of this file's slides it holds too


@dataclass(frozen=True)
class RelatedSummary:
    copies: list[FileRow]  # where the file is stored in the scanned places
    older_versions: list[VersionRef]  # nearest first
    newer_versions: list[VersionRef]  # nearest first
    recordings_showing: list[ShownIn]  # for a document
    decks_shown: list[ShownIn]  # for a recording
    shared_slides: list[SharedWith]  # other files holding the same slides, not already listed above


# --- names and revisions ----------------------------------------------------------------------------------------------

def revision_sort_key(rev: str | None) -> tuple | None:
    """A key that orders revisions of one kind: A < B < Z < AA, 1 < 1.1 < 2, R1A < R1B < R2A, and a preliminary
    PA1 < PA2 before its release A. None when the revision is unknown or not written in one of these ways."""
    text = (rev or "").strip().upper()
    if not text:
        return None
    if _NUMBER_REVISION.fullmatch(text):
        return ("number", *map(int, text.split(".")))
    if match := _R_STATE.fullmatch(text):
        return ("r-state", int(match[1]), _rank(match[2]))
    if match := _PRELIMINARY.fullmatch(text):
        return ("letter", _rank(match[1]), 0, int(match[2]))
    if match := _LETTERS.fullmatch(text):
        return ("letter", _rank(match[1]), 1, int(match[2] or 0))
    return None


def _rank(letters: str) -> int:
    """A = 1 ... Z = 26, then AA = 27."""
    rank = ord(letters[-1]) - ord("A") + 1
    return rank if len(letters) == 1 else 26 * (ord(letters[0]) - ord("A") + 1) + rank


def normalized_stem(name: str) -> str:
    """A file's name without its extension, revision and copy marks, in lower case with plain spaces:
    "Architecture_rev_C (1).pdf" gives "architecture"."""
    stem, before = Path(name).stem, None
    while stem != before:  # "Copy of Roadmap - Copy (2)" has three marks
        before, stem = stem, _COPY_MARKS.sub("", stem)
    return " ".join(_SEPARATORS.split(_REVISION.sub(" ", stem).lower())).strip()


@dataclass
class _Names:
    """What the names and properties of a document's files say."""

    paths: list[Path] = field(default_factory=list)
    revisions: set[str] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)
    stems: set[str] = field(default_factory=set)

    @property
    def revision(self) -> str | None:
        """The revision its names give; the latest of them if they disagree."""
        known = sorted((key, rev) for rev in self.revisions if (key := revision_sort_key(rev)) is not None)
        return known[-1][1] if known else None


def _documents(catalogue: Catalogue) -> dict[int, _Names]:
    """Every PDF and deck present in a place, or added in the app, with what its names say."""
    rows = catalogue.connection.execute(
        "SELECT f.content_id, f.path, f.revision, f.doc_number FROM files f JOIN contents c ON c.id = f.content_id "
        "WHERE c.kind = ANY(%s) AND f.state = ANY(%s) ORDER BY f.content_id, f.path",
        (list(DOCUMENT_KINDS), list(PRESENT_STATES))).fetchall()
    documents: dict[int, _Names] = defaultdict(_Names)
    for content_id, path, revision, doc_number in rows:
        names, name = documents[content_id], Path(path).name
        names.paths.append(Path(path))
        if rev := revision or revision_from_name(name):
            names.revisions.add(rev)
        if number := doc_number or doc_number_from_name_or_meta(name):
            names.numbers.add(number)
        names.stems.add(normalized_stem(name))
    return documents


def rebuild_version_links(catalogue: Catalogue) -> int:
    """Work out again which documents are versions of which, write down the links that changed, and return how many
    links there are.

    Documents with a document number are grouped by it; the others by their name without revision and copy marks,
    unless that name is too common to tell documents apart. In each group, each version links to the one just before
    it, by revision; versions with the same revision are not linked to each other.
    """
    with catalogue.transaction():
        # One rebuild at a time, whichever process runs it: the lock lasts until the caller's transaction ends, so a
        # second rebuild waits, then reads what the first one wrote.
        catalogue.connection.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-versions'))")
        links = _version_links(_documents(catalogue))
        written = set(catalogue.connection.execute("SELECT newer_id, older_id FROM content_versions").fetchall())
        with catalogue.connection.cursor() as cursor:
            if written - links:
                cursor.executemany("DELETE FROM content_versions WHERE newer_id = %s AND older_id = %s",
                                   sorted(written - links))
            if links - written:
                cursor.executemany("INSERT INTO content_versions (newer_id, older_id) VALUES (%s, %s) "
                                   "ON CONFLICT DO NOTHING", sorted(links - written))
        touched = {content_id for pair in links ^ written for content_id in pair}
        if touched:  # their pieces' superseded marks follow the links
            from ffdrive.search.pieces import refresh_superseded  # here: pieces uses this module

            refresh_superseded(catalogue, touched)
    return len(links)


def _version_links(documents: dict[int, _Names]) -> set[tuple[int, int]]:
    """Which documents are versions of which, as (newer, older) links between neighbouring revisions."""
    parent: dict[object, object] = {}

    def root(item: object) -> object:
        while parent.setdefault(item, item) != item:
            item = parent[item]
        return item

    for content_id, names in documents.items():
        keys = ([("number", n) for n in names.numbers] if names.numbers
                else [("stem", s) for s in names.stems if len(s) >= 3 and s not in GENERIC_NAMES])
        for key in keys:
            parent[root(("content", content_id))] = root(key)
    groups: dict[object, list[int]] = defaultdict(list)
    for content_id in documents:
        if ("content", content_id) in parent:
            groups[root(("content", content_id))].append(content_id)
    links: set[tuple[int, int]] = set()
    for members in groups.values():
        by_family: dict[str, dict[tuple, list[int]]] = defaultdict(lambda: defaultdict(list))
        for content_id in members:
            if (key := revision_sort_key(documents[content_id].revision)) is not None:
                by_family[key[0]][key].append(content_id)
        for levels in by_family.values():
            ordered = sorted(levels)
            for older, newer in zip(ordered, ordered[1:]):
                links |= {(n, o) for n in levels[newer] for o in levels[older]}
    return links


def version_order(catalogue: Catalogue, a: int, b: int) -> tuple[int, int]:
    """Two documents as (older, newer): by their version links, else by their revisions, else `b` first, so the
    document open in the viewer is shown as the newer one."""
    if b in {v.content_id for v in _chain(catalogue, a, "older")}:
        return b, a
    if b in {v.content_id for v in _chain(catalogue, a, "newer")}:
        return a, b
    documents = _documents(catalogue)
    key_a, key_b = (revision_sort_key(documents[c].revision) if c in documents else None for c in (a, b))
    if key_a is not None and key_b is not None and key_a[0] == key_b[0] and key_a != key_b:
        return (a, b) if key_a < key_b else (b, a)
    return b, a


# --- what changed between two versions --------------------------------------------------------------------------------

def diff_versions(catalogue: Catalogue, older_id: int, newer_id: int) -> list[SlideDiffEntry]:
    """Each slide of two versions, paired by picture and words, in the newer version's order; a removed slide comes
    after the slide it followed.

    1. The same slide, by the rules recordings are matched with: unchanged when its words and picture are the same,
       changed when the words wavered or the picture moved a little.
    2. The changed counterpart of a slide left over: half its words in common even when a number changed, or, for
       two slides with almost no words, a close picture.
    3. Older slides still left over were removed; newer ones were added.
    """
    from ffdrive.processing.match import SEARCH_DISTANCE, SURE_DISTANCE
    from ffdrive.core.words import MIN_WORDS, same_words, words_in_common, words_of

    older = [catalogue.get_slide(i) for i in catalogue.slides_of_source(older_id)]
    newer = [catalogue.get_slide(i) for i in catalogue.slides_of_source(newer_id)]
    said = without_template(older) | without_template(newer)  # slide id -> its words, its file's template left out
    paired: dict[int, tuple[int, Change]] = {}  # older index -> newer index and change
    taken: set[int] = set()

    def pair(candidates: list[tuple], change_of) -> None:
        for *_, i, j in sorted(candidates):  # the closest first
            if i not in paired and j not in taken:
                paired[i] = (j, change_of(i, j))
                taken.add(j)

    same: list[tuple] = []
    for i, a in enumerate(older):
        for j, b in enumerate(newer):
            distance = _distance(a, b)
            verdict = same_words(said[a.id], said[b.id]) if distance <= SEARCH_DISTANCE else False
            if verdict or (verdict is None and distance <= SURE_DISTANCE):
                same.append((distance, abs(i - j), i, j))
    pair(same, lambda i, j: "unchanged" if Counter(words_of(said[older[i].id])) == Counter(words_of(said[newer[j].id]))
         and _distance(older[i], newer[j]) <= UNCHANGED_DISTANCE else "changed")

    counterparts: list[tuple] = []
    for i, a in enumerate(older):
        for j, b in enumerate(newer):
            if i in paired or j in taken:
                continue
            share, distance = words_in_common(said[a.id], said[b.id]), _distance(a, b)
            few_words = len(words_of(said[a.id])) < MIN_WORDS and len(words_of(said[b.id])) < MIN_WORDS
            if (share is not None and share >= COUNTERPART_SHARE) or (few_words and distance <= COUNTERPART_DISTANCE):
                counterparts.append((-(share or 0.0), distance, abs(i - j), i, j))
    pair(counterparts, lambda i, j: "changed")

    by_newer = {j: (i, change) for i, (j, change) in paired.items()}
    entries: list[tuple[tuple, SlideDiffEntry]] = []
    for j, b in enumerate(newer):
        if j in by_newer:
            i, change = by_newer[j]
            a = older[i]
            entries.append(((j, 0, 0), SlideDiffEntry(change, a.id, a.page_number, b.id, b.page_number,
                                                      _tokens(said[a.id], said[b.id]))))
        else:
            entries.append(((j, 0, 0), SlideDiffEntry("added", None, None, b.id, b.page_number,
                                                      _tokens("", said[b.id]))))
    for i, a in enumerate(older):
        if i not in paired:
            follows = max((j for k, (j, _) in paired.items() if k < i), default=-1)
            entries.append(((follows, 1, i), SlideDiffEntry("removed", a.id, a.page_number, None, None,
                                                            _tokens(said[a.id], ""))))
    return [entry for _, entry in sorted(entries, key=lambda item: item[0])]


def _distance(a: SlideRecord, b: SlideRecord) -> int:
    return (a.phash ^ b.phash).bit_count()


def _shown(slide: SlideRecord) -> str:
    """The text the viewer shows for a slide: the closer reading where there is one."""
    return slide.read_text if slide.read_text is not None else slide.text


def _line_shape(line: str) -> str:
    """A line with its numbers set aside: "Ericsson Internal | Page 4" and "... Page 5" have the same shape."""
    return " ".join(_DIGITS.sub("#", line.lower()).split())


def without_template(slides: list[SlideRecord]) -> dict[int, str]:
    """Each slide's text, by slide id, without the lines its file repeats on most slides (a footer, a header, a
    classification, a page number), compared once their numbers are set aside. A template line is on at least
    MIN_TEMPLATE_SLIDES slides, so in a short file two slides that differ only by a number ("Radio 4480 power",
    "Radio 4490 power") keep their lines; a file of fewer slides keeps every line."""
    lines = {slide.id: [line.strip() for line in _shown(slide).splitlines() if line.strip()] for slide in slides}
    template: set[str] = set()
    if len(slides) >= MIN_TEMPLATE_SLIDES:
        seen = Counter(shape for kept in lines.values() for shape in {_line_shape(line) for line in kept})
        least = max(TEMPLATE_SHARE * len(slides), MIN_TEMPLATE_SLIDES)  # a footer is on three slides at least
        template = {shape for shape, count in seen.items() if count >= least}
    return {slide_id: "\n".join(line for line in kept if _line_shape(line) not in template)
            for slide_id, kept in lines.items()}


def _tokens(older_text: str, newer_text: str) -> list[Token]:
    """The words of two texts, as written, marked same, removed or added. Words are compared without case and
    punctuation; marks such as bullets are left out."""
    from ffdrive.core.words import _is_number

    def words(text: str) -> list[tuple[str, str]]:
        return [(word, key) for word in text.split() if (key := "".join(_WORD.findall(word.lower())))]

    a, b = words(older_text), words(newer_text)
    tokens: list[Token] = []
    matcher = SequenceMatcher(None, [key for _, key in a], [key for _, key in b], autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            tokens += [("same", word, _is_number(key)) for word, key in b[j1:j2]]
            continue
        tokens += [("removed", word, _is_number(key)) for word, key in a[i1:i2]]
        tokens += [("added", word, _is_number(key)) for word, key in b[j1:j2]]
    return tokens


# --- what else a file is related to -----------------------------------------------------------------------------------

def related_to(catalogue: Catalogue, content_id: int) -> RelatedSummary:
    """Where a file is stored, its other versions, the recordings that show it or the documents it shows, and the
    other files that hold some of its slides."""
    from ffdrive.storage.inventory import Inventory

    older, newer = _chain(catalogue, content_id, "older"), _chain(catalogue, content_id, "newer")
    showing = _shown_in(catalogue, (
        "SELECT spans.content_id, min(spans.start_s), count(DISTINCT spans.slide_id) FROM spans "
        "JOIN slides ON slides.id = spans.slide_id WHERE slides.origin_content_id = %(id)s "
        "AND spans.content_id <> %(id)s GROUP BY spans.content_id"), content_id)
    shown = _shown_in(catalogue, (
        "SELECT slides.origin_content_id, min(spans.start_s), count(DISTINCT slides.id) FROM spans "
        "JOIN slides ON slides.id = spans.slide_id JOIN contents c ON c.id = slides.origin_content_id "
        "WHERE spans.content_id = %(id)s AND slides.origin_content_id <> %(id)s AND c.kind = ANY(%(kinds)s) "
        "GROUP BY slides.origin_content_id"), content_id)
    kind = _kind_and_name(catalogue, content_id)[0]
    # A document lists the recordings that show it apart; for a recording, the other recordings showing its slides
    # are files with the same slides.
    listed = ({content_id} | {v.content_id for v in older + newer} | {s.content_id for s in shown}
              | ({s.content_id for s in showing} if kind in DOCUMENT_KINDS else set()))
    return RelatedSummary(Inventory(catalogue).copies_of(content_id), older, newer, showing, shown,
                          _shared(catalogue, content_id, listed))


def _chain(catalogue: Catalogue, content_id: int, direction: Literal["older", "newer"]) -> list[VersionRef]:
    """The versions before or after a file, nearest first."""
    step = ("SELECT older_id FROM content_versions WHERE newer_id = ANY(%s)" if direction == "older"
            else "SELECT newer_id FROM content_versions WHERE older_id = ANY(%s)")
    seen, found, frontier = {content_id}, [], [content_id]
    while frontier:
        nearest = sorted({row[0] for row in catalogue.connection.execute(step, (frontier,)).fetchall()} - seen)
        seen |= set(nearest)
        found += nearest
        frontier = nearest
    documents = _documents(catalogue)
    return [_version(catalogue, other, documents.get(other)) for other in found]


def _version(catalogue: Catalogue, content_id: int, names: _Names | None) -> VersionRef:
    kind, name = _kind_and_name(catalogue, content_id)
    return VersionRef(content_id, name, kind, names.revision if names else None,
                      len(catalogue.slides_of_source(content_id)))


def _kind_and_name(catalogue: Catalogue, content_id: int) -> tuple[str, str]:
    """A content's kind, and the name it was added under, else the first name it has in a place."""
    row = catalogue.connection.execute(
        "SELECT c.kind, COALESCE(c.added_path, (SELECT min(f.path) FROM files f WHERE f.content_id = c.id)) "
        "FROM contents c WHERE c.id = %s", (content_id,)).fetchone()
    return row[0], Path(row[1]).name if row[1] else f"file {content_id}"


def _shown_in(catalogue: Catalogue, query: str, content_id: int) -> list[ShownIn]:
    shown = []
    for other, start, count in catalogue.connection.execute(query, {"id": content_id, "kinds": list(DOCUMENT_KINDS)}):
        kind, name = _kind_and_name(catalogue, other)
        shown.append(ShownIn(other, name, kind, float(start), count))
    return sorted(shown, key=lambda s: (s.name.lower(), s.content_id))


def _shared(catalogue: Catalogue, content_id: int, listed: set[int]) -> list[SharedWith]:
    """The other files holding some of this file's slides (slide_holders). Files already listed as versions,
    recordings or decks are left out, and so is every file of this file's own document (documents_of), as the
    relation run leaves them out."""
    shared = []
    holders = slide_holders(catalogue, content_id)
    document = documents_of(catalogue, {content_id, *holders})
    for other, slides in holders.items():
        if other not in listed and document[other] != document[content_id]:
            kind, name = _kind_and_name(catalogue, other)
            shared.append(SharedWith(other, name, kind, len(slides)))
    return sorted(shared, key=lambda s: (-s.slides, s.name.lower(), s.content_id))


def _slides_shown_by(catalogue: Catalogue, content_id: int) -> list[int]:
    """The slides of other files a recording shows."""
    return [row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT slide_id FROM spans WHERE content_id = %s AND slide_id IS NOT NULL", (content_id,))]


def slide_count(catalogue: Catalogue, content_id: int) -> int:
    """How many slides a content holds: its own, and those of other files it shows."""
    return len(set(catalogue.slides_of_source(content_id)) | set(_slides_shown_by(catalogue, content_id)))


class SlideMemory:
    """Slides, and each file's slide words with its template left out, read once and kept for every slide_holders
    call of one relation run, as a deck's slides are compared again from every file that matches it."""

    def __init__(self, catalogue: Catalogue):
        self._catalogue = catalogue
        self._slides: dict[int, SlideRecord] = {}
        self._said: dict[int, dict[int, str]] = {}  # file -> its slides' words, its template left out

    def slide(self, slide_id: int) -> SlideRecord:
        if slide_id not in self._slides:
            self._slides[slide_id] = self._catalogue.get_slide(slide_id)
        return self._slides[slide_id]

    def words(self, slide: SlideRecord) -> str:
        if slide.origin_source_id not in self._said:
            self._said[slide.origin_source_id] = without_template(
                [self.slide(i) for i in self._catalogue.slides_of_source(slide.origin_source_id)])
        return self._said[slide.origin_source_id].get(slide.id, _shown(slide))


def slide_holders(catalogue: Catalogue, content_id: int, memory: SlideMemory | None = None) -> dict[int, set[int]]:
    """The other contents holding some of this content's slides, each with those slides: the same slide shown by
    another recording, or a slide drawn alike (SHARED_DISTANCE) with the same words in another file, its template
    left out. The viewer's Related tab and the relation run both use it, so they always agree."""
    from ffdrive.core.words import same_words

    memory = memory or SlideMemory(catalogue)
    own = catalogue.slides_of_source(content_id) + _slides_shown_by(catalogue, content_id)
    holders: dict[int, set[int]] = defaultdict(set)  # other file -> its slides that are also this file's
    for slide_id in dict.fromkeys(own):
        slide = memory.slide(slide_id)
        for (other,) in catalogue.connection.execute(
                "SELECT DISTINCT content_id FROM spans WHERE slide_id = %s AND content_id <> %s",
                (slide_id, content_id)):
            holders[other].add(slide_id)
        for match_id, _ in catalogue.find_slides_by_fingerprint(slide.phash, SHARED_DISTANCE):
            if match_id == slide_id:
                continue
            match = memory.slide(match_id)
            if match.origin_source_id != content_id and same_words(memory.words(slide), memory.words(match)):
                holders[match.origin_source_id].add(slide_id)
    return dict(holders)


def documents_of(catalogue: Catalogue, contents: set[int]) -> dict[int, str]:
    """Which document each content is: copies stored differently are one document (the same content fingerprint, by
    the same key duplicate detection uses), and so are all the versions linked to each other, however far apart.
    The relation run and the Related tab both use it."""
    links = catalogue.connection.execute("SELECT newer_id, older_id FROM content_versions").fetchall()
    wanted = contents | {content_id for link in links for content_id in link}
    keys = dict(catalogue.connection.execute(  # the key duplicate detection compares (storage/duplicates.py)
        "SELECT id, CASE WHEN content_sha256 IS NULL THEN 'bytes:' || sha256 "
        "ELSE content_method || ':' || content_sha256 END FROM contents WHERE id = ANY(%s)", (sorted(wanted),)))
    parent: dict[str, str] = {}

    def root(key: str) -> str:
        path = []
        while parent.setdefault(key, key) != key:
            path.append(key)
            key = parent[key]
        for step in path:  # each key on the way now points to the root at once
            parent[step] = key
        return key

    for newer, older in links:
        parent[root(keys[newer])] = root(keys[older])
    return {content_id: root(keys[content_id]) for content_id in contents}
