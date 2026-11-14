"""Links between scanned files: copies, versions, shared slides, mentions and verified sub-clips."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import combinations
from pathlib import Path

import ahocorasick

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.readable import clock
from ffdrive.processing.subclips import MIN_MATCHED_SHARE
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.near_duplicates import find_near_duplicates

KINDS = ("same_content", "version_of", "shares_slides", "mentions", "part_of", "same_topic")
DIRECTED = ("version_of", "mentions", "part_of")
SOURCE = "ffdrive"
MIN_NUMBER = 4  # a document number shorter than this names nothing for certain
MIN_STEM = 6  # nor does a shorter name
MIN_FULL_STEM = 3  # written with its extension, a name may be shorter: "rf_io.pdf", never "a.pdf"
MAX_NAMED = 3  # a name more documents than this share names none of them


@dataclass(frozen=True)
class Relation:
    from_file: int
    to_file: int
    kind: str
    strength: float
    evidence: str

    def stored(self) -> Relation:
        if self.kind not in DIRECTED and self.from_file > self.to_file:
            return replace(self, from_file=self.to_file, to_file=self.from_file)
        return self


@dataclass(frozen=True)
class RelationsReport:
    added: int
    updated: int
    removed: int


def _keep(found: dict[tuple[int, int, str], Relation], relation: Relation) -> None:
    stored = relation.stored()
    if stored.from_file == stored.to_file:
        return
    key = (stored.from_file, stored.to_file, stored.kind)
    before = found.get(key)
    if before is None or stored.strength > before.strength:
        found[key] = stored


def find_relations(catalogue: Catalogue) -> list[Relation]:
    """Read-only scan of all links among active files in scanned places."""
    found: dict[tuple[int, int, str], Relation] = {}

    for group in find_duplicates(catalogue):  # every copy is the same content as every other, not only the kept one
        evidence = "identical file bytes" if group.match == "same bytes" else "identical content"
        for one, other in combinations(group.copies, 2):
            _keep(found, Relation(one.id, other.id, "same_content", 1.0, evidence))

    for newer_id, older_id, newer_rev, older_rev in _version_file_pairs(catalogue):
        evidence = (
            f"rev {newer_rev} updates rev {older_rev}"
            if newer_rev and older_rev
            else f"rev {newer_rev} updates an earlier version"
            if newer_rev
            else "newer version"
        )
        _keep(found, Relation(newer_id, older_id, "version_of", 0.9, evidence))

    _shared_slides(catalogue, found)
    _mentions(catalogue, found)

    for child_id, parent_id, parent_name, matched_share, offset_s, end_s in _subclip_file_pairs(catalogue):
        strength = max(0.05, min(1.0, round(float(matched_share), 2)))
        evidence = f"part of {parent_name}, {clock(offset_s)} to {clock(end_s)}"
        _keep(found, Relation(child_id, parent_id, "part_of", strength, evidence))

    for pair in find_near_duplicates(catalogue):
        if pair.older_file.place_kind == "app" or pair.newer_file.place_kind == "app":
            continue
        if pair.relation == "version":
            _keep(found, Relation(pair.newer_file.id, pair.older_file.id, "version_of", 0.9, "newer revision"))
        elif pair.relation == "shared_slides":
            strength = min(0.95, max(0.25, float(pair.containment_share or 0.25)))
            evidence = (
                f"{pair.unchanged_slides} slides in common"
                if pair.unchanged_slides is not None
                else "slides in common"
            )
            _keep(found, Relation(pair.older_file.id, pair.newer_file.id, "shares_slides", strength, evidence))

    return list(found.values())


def has_source_relations(catalogue: Catalogue, source: str) -> bool:
    return (
        catalogue.connection.execute("SELECT 1 FROM relations WHERE source = %s LIMIT 1", (source,)).fetchone()
        is not None
    )


def write_source_relations(
    catalogue: Catalogue,
    source: str,
    relations: Iterable[Relation],
    now: datetime,
) -> RelationsReport:
    """Replace `source`'s rows in `relations` with `relations` inside one transaction."""
    wanted = {(stored.from_file, stored.to_file, stored.kind): stored for rel in relations
              if (stored := rel.stored()).from_file != stored.to_file}
    with catalogue.transaction():
        existing = {
            (int(row[1]), int(row[2]), str(row[3])): row
            for row in catalogue.connection.execute(
                "SELECT id, from_file, to_file, kind, strength, evidence FROM relations WHERE source = %s",
                (source,),
            ).fetchall()
        }
        added = updated = 0
        for key, relation in wanted.items():
            before = existing.get(key)
            if before is None:
                catalogue.connection.execute(
                    "INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (*key, relation.strength, relation.evidence, source, now),
                )
                added += 1
                continue
            if abs(float(before[4]) - relation.strength) > 1e-6 or before[5] != relation.evidence:
                updated += 1
            catalogue.connection.execute(
                "UPDATE relations SET strength = %s, evidence = %s, computed_at = %s WHERE id = %s",
                (relation.strength, relation.evidence, now, before[0]),
            )
        gone = [int(row[0]) for key, row in existing.items() if key not in wanted]
        if gone:
            catalogue.connection.execute("DELETE FROM relations WHERE id = ANY(%s)", (gone,))
    return RelationsReport(added=added, updated=updated, removed=len(gone))


def run_relations(catalogue: Catalogue, now: datetime) -> RelationsReport:
    """Replace the `SOURCE` and `kg` rows in `relations` with the latest computed links."""
    from ffdrive.kg.service import sync_kg_file_relations

    base = write_source_relations(catalogue, SOURCE, find_relations(catalogue), now)
    kg = sync_kg_file_relations(catalogue, now)
    return RelationsReport(
        added=base.added + kg.added,
        updated=base.updated + kg.updated,
        removed=base.removed + kg.removed,
    )


def _version_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, str | None, str | None]]:
    return catalogue.connection.execute(
        "SELECT fn.id, fo.id, fn.revision, fo.revision "
        "FROM content_versions cv "
        "JOIN files fn ON fn.content_id = cv.newer_id AND fn.state IN ('active', 'compressed') "
        "JOIN places pn ON pn.id = fn.place_id AND pn.kind <> 'app' "
        "JOIN files fo ON fo.content_id = cv.older_id AND fo.state IN ('active', 'compressed') "
        "JOIN places po ON po.id = fo.place_id AND po.kind <> 'app' "
        "WHERE fn.id <> fo.id "
        "ORDER BY fn.id, fo.id"
    ).fetchall()


def _shared_slides(catalogue: Catalogue, found: dict[tuple[int, int, str], Relation]) -> None:
    """Files holding the same slides, by the rule the viewer's Related tab uses (slide_holders): a recording and the
    deck or PDF it shows, two recordings showing the same slides, and two decks or PDFs with a slide drawn alike and
    saying the same words. Two files of one document, copies or versions of it, are related as such and never
    also as sharing slides, as the Related tab lists them apart. Its strength is the share of the smaller file's
    slides they share, and every file of each content takes part."""
    from ffdrive.processing.versions import SlideMemory, documents_of, slide_count, slide_holders  # heavy modules

    shared: dict[tuple[int, int], int] = {}  # (content, content) -> how many slides they share
    memory = SlideMemory(catalogue)  # each slide and each file's words are read once for the whole run
    for content_id in _contents_with_slides(catalogue):
        for other, slides in slide_holders(catalogue, content_id, memory).items():
            pair = (min(content_id, other), max(content_id, other))
            shared[pair] = max(shared.get(pair, 0), len(slides))
    document = documents_of(catalogue, {content_id for pair in shared for content_id in pair})
    shared = {pair: number for pair, number in shared.items() if document[pair[0]] != document[pair[1]]}
    contents = {content_id for pair in shared for content_id in pair}
    counts = {content_id: slide_count(catalogue, content_id) for content_id in contents}
    files = _place_files_of(catalogue, contents)
    for (one, other), number in shared.items():
        strength = min(0.95, max(0.25, round(number / max(1, min(counts[one], counts[other])), 2)))
        evidence = f"{number} shared {'slide' if number == 1 else 'slides'}"
        for one_file in files.get(one, []):
            for other_file in files.get(other, []):
                _keep(found, Relation(one_file, other_file, "shares_slides", strength, evidence))


def _mentions(catalogue: Catalogue, found: dict[tuple[int, int, str], Relation]) -> None:
    """A file mentions another when the words of its pages, slides or speech hold the other's document number, its
    name written in full, or its name without the extension, as a whole: never inside a longer word, name or number
    (_terms says which names count). A name shared by more than MAX_NAMED documents names none of them for
    certain, so it counts for none: "index.html", "Notes.txt". A file never mentions a file of its own document
    (copies and versions of it), nor one only by a name or number they share, such as its own title on its cover:
    that is the file naming itself."""
    from ffdrive.processing.versions import documents_of  # here: processing modules are heavy

    candidates = _mention_candidates(catalogue)
    document = documents_of(catalogue, {content_id for _, _, _, content_id, _ in candidates if content_id is not None})
    document_of = {file_id: document.get(content_id, f"file:{file_id}") for file_id, _, _, content_id, _ in candidates}
    terms: dict[str, list[tuple[int, str, float]]] = defaultdict(list)  # lower case -> (file, evidence, strength)
    for file_id, name, doc_number, _, _ in candidates:
        for term, evidence, strength in _terms(name, doc_number):
            terms[term].append((file_id, evidence, strength))
    numbers = {doc_number.lower() for _, _, doc_number, _, _ in candidates if doc_number}
    terms = {term: named for term, named in terms.items()  # a document number names one document, in all versions
             if term in numbers or len({document_of[file_id] for file_id, _, _ in named}) <= MAX_NAMED}
    if not terms:
        return
    automaton = ahocorasick.Automaton()  # every name and number at once, in one pass over each text
    for term in terms:
        automaton.add_word(term, term)
    automaton.make_automaton()
    said: dict[int | None, set[str]] = {}  # the terms each content's words hold, worked out once for its copies
    for from_id, name, doc_number, content_id, text in candidates:
        if not text:
            continue
        if content_id not in said:
            said[content_id] = _named(automaton, text.lower())
        own = {term for term, _, _ in _terms(name, doc_number)}
        for term in said[content_id] - own:
            for to_id, evidence, strength in terms[term]:
                if document_of[to_id] != document_of[from_id]:
                    _keep(found, Relation(from_id, to_id, "mentions", strength, evidence))


def _named(automaton: ahocorasick.Automaton, text: str) -> set[str]:
    """The terms a text names as a whole: not inside a longer word, name or number ("0490" in "0490-01", "plan" in
    "planning"), and not inside a longer term found at the same place, so "roadmap.pdf" names the PDF alone and
    never also every other file called "roadmap", and "1/155 19-FGC 101 0490" names that number before
    "155 19-FGC 101 0490". A path before a name is fine: "docs/Roadmap.pdf" names Roadmap.pdf."""
    spans = []
    for end, term in automaton.iter(text):
        start = end - len(term) + 1
        before = text[start - 1] if start > 0 else " "
        after = text[end + 1:end + 3]
        if not (before.isalnum() or before == "_") and not (after[:1].isalnum() or after[:1] == "_"
                                                             or (after[:1] == "-" and after[1:2].isdigit())):
            spans.append((start, end, term))
    named, reach = set(), -1
    for start, end, term in sorted(spans, key=lambda span: (span[0], -span[1])):  # at each place, the longest first
        if end > reach:
            named.add(term)
            reach = max(reach, end)
    return named


def _terms(name: str, doc_number: str | None) -> list[tuple[str, str, float]]:
    """What another file's words name a file by, in lower case, each with its evidence and strength: its document
    number (MIN_NUMBER characters or more); its name written in full, extension included, which names it even when
    short (rf_io.pdf), with a name of MIN_FULL_STEM characters or more before the extension; and its name without the
    extension, which needs MIN_STEM characters, as a short word is more often just a word."""
    found = []
    if doc_number and len(doc_number) >= MIN_NUMBER:
        found.append((doc_number.lower(), f"mentions document {doc_number}", 0.75))
    stem = Path(name).stem
    if Path(name).suffix and len(stem) >= MIN_FULL_STEM:
        found.append((name.lower(), f"mentions {name}", 0.55))
    if len(stem) >= MIN_STEM:
        found.append((stem.lower(), f"mentions {name}", 0.55))
    return found


def _contents_with_slides(catalogue: Catalogue) -> list[int]:
    """The contents holding slides, their own or other files' slides they show, by id."""
    return [row[0] for row in catalogue.connection.execute(
        "SELECT origin_content_id FROM slides WHERE origin_content_id IS NOT NULL "
        "UNION SELECT content_id FROM spans WHERE slide_id IS NOT NULL ORDER BY 1")]


def _place_files_of(catalogue: Catalogue, content_ids: set[int]) -> dict[int, list[int]]:
    """The active files in scanned places that hold each of these contents, by content."""
    files: dict[int, list[int]] = {}
    for content_id, file_id in catalogue.connection.execute(
            "SELECT f.content_id, f.id FROM files f JOIN places p ON p.id = f.place_id "
            "WHERE p.kind <> 'app' AND f.state IN ('active', 'compressed') AND f.content_id = ANY(%s) ORDER BY f.id",
            (sorted(content_ids),)):
        files.setdefault(content_id, []).append(file_id)
    return files


def _mention_candidates(catalogue: Catalogue) -> list[tuple[int, str, str | None, int | None, str]]:
    """Every active file in a scanned place: (id, name, document number, content id, the words of its pieces). The
    words are what is on its pages and slides and what is said in it, never the header each piece starts with, which
    names the file itself."""
    return catalogue.connection.execute(
        "SELECT f.id, regexp_replace(f.path, '^.*/', ''), f.doc_number, f.content_id, "
        "  coalesce((SELECT string_agg(p.slide_text || ' ' || p.spoken_text, ' ' ORDER BY p.ordinal) "
        "            FROM pieces p WHERE p.content_id = f.content_id), '') "
        "FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE pl.kind <> 'app' AND f.state IN ('active', 'compressed') ORDER BY f.id").fetchall()


def _subclip_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, str, float, float, float]]:
    return catalogue.connection.execute(
        "SELECT fc.id, fp.id, regexp_replace(fp.path, '^.*/', ''), rs.matched_share, rs.offset_s, rs.end_s "
        "FROM recording_subclips rs "
        "JOIN files fc ON fc.content_id = rs.child_content_id AND fc.state = 'active' "
        "JOIN places pc ON pc.id = fc.place_id AND pc.kind <> 'app' "
        "JOIN files fp ON fp.content_id = rs.parent_content_id AND fp.state = 'active' "
        "JOIN places pp ON pp.id = fp.place_id AND pp.kind <> 'app' "
        "WHERE rs.quality_ok AND rs.matched_share >= %s AND fc.id <> fp.id "
        "ORDER BY fc.id, fp.id",
        (MIN_MATCHED_SHARE,),
    ).fetchall()
