from __future__ import annotations

import mimetypes
import stat
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ffdrive.core.kinds import content_kind, kind_of
from ffdrive.core.models import FileRow, PieceRecord
from ffdrive.core.catalogue import Catalogue
from ffdrive.storage import relation_map as db
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relation_map import NotVisible
from ffdrive.storage.relations import DIRECTED, KINDS

MAX_SEEDS = 20  # the most files an export starts from
MAX_STEPS = 3  # the most steps it follows the map from them
MAX_FILES = 200  # the most files it takes in; at each step the weakest links are left out first
MAX_AS_IS_BYTES = 1_000_000  # a larger plain-text file is exported by name only
PART_CHARS = 1500  # a plain-text file is cut into parts of whole lines up to this long, as search cuts speech
READ, AS_IS, NOT_READ, NO_TEXT, UNREADABLE = "read", "as is", "not read", "no text", "cannot be read"
# Files ffdrive does not read, whose text an agent reads as it is: data, logs and settings.
AS_IS_TYPES = ("application/json", "application/xml", "application/x-yaml", "application/yaml", "application/toml")


class ExportRefused(ValueError):
    pass


@dataclass(frozen=True)
class Choice:
    """What to export: the files to start from, and how far to follow the relation map from them."""

    seeds: tuple[int, ...]
    steps: int
    kinds: tuple[str, ...]  # the kinds of relation followed
    min_strength: float  # a weaker relation is not followed
    newest_only: bool  # an older version of a document in the group is left out


@dataclass(frozen=True)
class Reached:
    """How a file came into the group: a file to start from (step 0), or one step on from `via`."""

    step: int
    via: int | None
    kind: str | None
    forward: bool  # the relation runs from `via` to this file; only matters for a directed kind
    evidence: str | None
    strength: float | None


@dataclass(frozen=True)
class Lines:
    """A part of a plain-text file exported as it is: its lines `first` to `last`, counted from 1."""

    first: int
    last: int
    text: str


@dataclass
class Member:
    """One document of the group: a file and its copies, one text."""

    key: str  # D01, D02, ... in reading order
    files: list[FileRow]  # the copies, the one reached first first
    reached: Reached
    reached_from: str | None  # the document it was reached from
    text: str  # READ, AS_IS, NOT_READ, NO_TEXT or UNREADABLE
    why: str | None  # why there is no text
    pieces: list[PieceRecord]  # what ffdrive read of it, when READ
    lines: list[Lines]  # the file's own text, when AS_IS
    newer: str | None = None  # with newest_only: the newer version it is left out for

    @property
    def characters(self) -> int:
        return sum(len(p.slide_text) + len(p.spoken_text) for p in self.pieces) + sum(len(p.text) for p in self.lines)

    @property
    def main(self) -> FileRow:
        return self.files[0]

    @property
    def kind(self) -> str:
        return content_kind(self.main.path)

    @property
    def title(self) -> str:
        first = next((line.strip() for piece in self.pieces for line in piece.slide_text.splitlines() if line.strip()),
                     None)
        return first or self.main.path.stem


@dataclass(frozen=True)
class Link:
    """A relation between two documents of the group, the strongest of those between their files."""

    from_doc: str
    to_doc: str
    kind: str
    directed: bool
    strength: float
    evidence: str


@dataclass(frozen=True)
class Group:
    choice: Choice
    viewer: str
    documents: list[Member]  # in the export, in reading order
    left_out: list[Member]  # older versions, with newest_only
    links: list[Link]  # among the documents in the export
    roots: dict[str, str]  # each place's folder, by name
    cut: int  # files the map led to beyond MAX_FILES


def check_choice(seeds: Iterable[int], steps: int, kinds: Iterable[str], min_strength: float,
                 newest_only: bool) -> Choice:
    seeds, kinds = tuple(dict.fromkeys(seeds)), tuple(dict.fromkeys(kinds))
    if not seeds:
        raise ExportRefused("choose at least one file to start from")
    if len(seeds) > MAX_SEEDS:
        raise ExportRefused(f"start from at most {MAX_SEEDS} files")
    if not 0 <= steps <= MAX_STEPS:
        raise ExportRefused(f"follow the map at most {MAX_STEPS} steps")
    if unknown := [kind for kind in kinds if kind not in KINDS]:
        raise ExportRefused(f"no relation kind called {unknown[0]}")
    if not 0 <= min_strength <= 1:
        raise ExportRefused("the least strength is between 0 and 1")
    return Choice(seeds, steps, kinds, min_strength, newest_only)


def gather(catalogue: Catalogue, choice: Choice, viewer: str, principals: Iterable[str]) -> Group:
    """The files to start from and those the relation map leads to from them, step by step, as documents: copies of
    one content are one document, read once. Only files the viewer may view are followed or exported."""
    visible = db.visible_files(catalogue, principals)
    if hidden := [seed for seed in choice.seeds if seed not in visible]:
        raise NotVisible(f"no file {hidden[0]} you may view")
    reached, cut = _follow(catalogue, choice, set(visible))
    files = Inventory(catalogue).files_by_ids(set(reached))
    members = _documents(catalogue, choice, reached, files)
    links = _links(catalogue, members)
    left_out = _older(members, links) if choice.newest_only else []
    gone = {member.key for member in left_out}
    kept = [member for member in members if member.key not in gone]
    # the documents in the export are numbered first, without gaps, and those left out after them
    names = {member.key: f"D{n:02d}" for n, member in enumerate(kept + left_out, start=1)}
    for member in members:
        member.key, member.reached_from = names[member.key], names.get(member.reached_from)
        member.newer = names.get(member.newer)
    kept_links = [_renamed(link, names) for link in links if link.from_doc not in gone and link.to_doc not in gone]
    return Group(choice, viewer, kept, left_out, sorted(kept_links, key=lambda link: (link.from_doc, link.to_doc,
                                                                                      link.kind)),
                 Inventory(catalogue).place_roots(), cut)


def _renamed(link: Link, names: dict[str, str]) -> Link:
    start, end = names[link.from_doc], names[link.to_doc]
    if not link.directed and end < start:
        start, end = end, start
    return Link(start, end, link.kind, link.directed, link.strength, link.evidence)


def _follow(catalogue: Catalogue, choice: Choice, visible: set[int]) -> tuple[dict[int, Reached], int]:
    reached = {seed: Reached(0, None, None, True, None, None) for seed in choice.seeds}
    frontier, cut = set(choice.seeds), 0
    for step in range(1, choice.steps + 1):
        found: dict[int, Reached] = {}
        for one, other, kind, strength, evidence in db.relations_touching(catalogue, frontier):
            if kind not in choice.kinds or strength < choice.min_strength:
                continue
            for here, there in ((one, other), (other, one)):
                if here in frontier and there in visible and there not in reached \
                        and (there not in found or found[there].strength < strength):
                    found[there] = Reached(step, here, kind, here == one, evidence, strength)
        ranked = sorted(found, key=lambda file_id: (-found[file_id].strength, file_id))
        room = max(MAX_FILES - len(reached), 0)
        cut += max(len(ranked) - room, 0)
        frontier = set(ranked[:room])
        reached |= {file_id: found[file_id] for file_id in ranked[:room]}
        if not frontier:
            break
    return reached, cut


def _documents(catalogue: Catalogue, choice: Choice, reached: dict[int, Reached],
               files: dict[int, FileRow]) -> list[Member]:
    """The files as documents: those with the same content, or related as the same content, are copies of one."""
    parent = {file_id: file_id for file_id in reached}

    def root(file_id: int) -> int:
        while parent[file_id] != file_id:
            parent[file_id] = parent[parent[file_id]]
            file_id = parent[file_id]
        return file_id

    by_content: dict[int, int] = {}
    for file_id, row in files.items():
        if row.content_id is not None:
            parent[root(file_id)] = root(by_content.setdefault(row.content_id, file_id))
    for one, other, kind, _, _, _ in db.relations_among(catalogue, set(reached)):
        if kind == "same_content":
            parent[root(one)] = root(other)
    copies: dict[int, list[int]] = {}
    for file_id in reached:
        copies.setdefault(root(file_id), []).append(file_id)
    seed_order = {seed: n for n, seed in enumerate(choice.seeds)}

    def first(file_id: int) -> tuple:
        how = reached[file_id]
        return how.step, seed_order.get(file_id, len(seed_order)), -(how.strength or 0), files[file_id].path.name, \
            file_id

    groups = sorted((sorted(ids, key=first) for ids in copies.values()), key=lambda ids: first(ids[0]))
    keys = {file_id: f"D{n:02d}" for n, ids in enumerate(groups, start=1) for file_id in ids}
    members = []
    for ids in groups:
        rows = [files[file_id] for file_id in ids]
        how = reached[ids[0]]
        text, why, pieces, lines = _text(catalogue, rows)
        members.append(Member(keys[ids[0]], rows, how, keys.get(how.via) if how.via is not None else None, text, why,
                              pieces, lines))
    return members


def _text(catalogue: Catalogue, rows: list[FileRow]) -> tuple[str, str | None, list[PieceRecord], list[Lines]]:
    """What the export holds of a document: the pieces of the first copy whose content ffdrive read; for a plain-text
    file it has not read, such as notes, a CSV table or a log, the file's own text, which an agent reads as it is."""
    for row in rows:
        if row.content_id is not None and (pieces := catalogue.pieces_of(row.content_id)):
            return READ, None, pieces, []
    main = rows[0]
    if all(row.content_id is None for row in rows):
        why = main.note or ("the file is empty" if main.state == "empty" else "its bytes cannot be read")
        return UNREADABLE, why, [], []
    if not _plain_text(main.path):
        if kind_of(main.path) is not None:
            return NOT_READ, "not added to the library yet, so its text is not read", [], []
        return NO_TEXT, "ffdrive reads no text from this kind of file", [], []
    if main.state == "compressed":
        if main.size_bytes > MAX_AS_IS_BYTES:
            return NO_TEXT, f"a text file larger than {MAX_AS_IS_BYTES // 1_000_000} MB is exported by name only", [], []
        from ffdrive.extraction.rebuilt import rebuild_copy
        from ffdrive.reconstruct.reconstruct import RebuildError

        with tempfile.TemporaryDirectory() as tmp:
            rebuilt = Path(tmp) / main.path.name
            try:
                rebuild_copy(catalogue, main.id, rebuilt)
            except RebuildError as error:
                return UNREADABLE, f"it cannot be rebuilt from its flag file: {error}", [], []
            return AS_IS, None, [], _parts(rebuilt.read_text(encoding="utf-8", errors="replace"))
    try:
        st = main.path.lstat()
    except OSError:
        return UNREADABLE, "the file is no longer where the last scan found it", [], []
    if not stat.S_ISREG(st.st_mode):
        return UNREADABLE, "the file is no longer a regular file", [], []
    if st.st_size > MAX_AS_IS_BYTES:
        return NO_TEXT, f"a text file larger than {MAX_AS_IS_BYTES // 1_000_000} MB is exported by name only", [], []
    return AS_IS, None, [], _parts(main.path.read_text(encoding="utf-8", errors="replace"))


def _plain_text(path: Path) -> bool:
    media = mimetypes.guess_type(path.name)[0] or ""
    return media.startswith("text/") or media in AS_IS_TYPES or path.suffix.lower() in (".yaml", ".yml", ".toml")


def _parts(text: str) -> list[Lines]:
    """A plain-text file in parts of whole lines, each up to PART_CHARS long unless one line is longer."""
    parts: list[Lines] = []
    first, taken = 1, []
    for number, line in enumerate(text.splitlines(), start=1):
        if taken and sum(len(kept) + 1 for kept in taken) + len(line) > PART_CHARS:
            parts.append(Lines(first, number - 1, "\n".join(taken)))
            first, taken = number, []
        taken.append(line)
    if taken:
        parts.append(Lines(first, first + len(taken) - 1, "\n".join(taken)))
    return parts


def _links(catalogue: Catalogue, members: list[Member]) -> list[Link]:
    doc_of = {row.id: member.key for member in members for row in member.files}
    best: dict[tuple[str, str, str], Link] = {}
    for one, other, kind, strength, evidence, _ in db.relations_among(catalogue, set(doc_of)):
        start, end = doc_of[one], doc_of[other]
        if start == end:
            continue
        directed = kind in DIRECTED
        if not directed and end < start:
            start, end = end, start
        key = (start, end, kind)
        if key not in best or best[key].strength < strength:
            best[key] = Link(start, end, kind, directed, strength, evidence)
    return sorted(best.values(), key=lambda link: (link.from_doc, link.to_doc, link.kind))


def _older(members: list[Member], links: list[Link]) -> list[Member]:
    """The documents a newer version in the group updates: version_of runs from the newer to the older. A document
    to start from is never left out."""
    newer = {link.to_doc: link.from_doc for link in links if link.kind == "version_of"}
    left = []
    for member in members:
        if member.key in newer and member.reached.step > 0:
            member.newer = newer[member.key]
            left.append(member)
    return left
