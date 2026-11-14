"""Pieces: the unit of search and of evidence.

A recording's piece is one section of its viewer, a slide on screen or a stretch said with nothing on screen, with
what was said meanwhile. A PDF's or deck's piece is one page or slide, with a deck slide's speaker notes. Pieces are
built from the catalogue as text at the end of processing, without any model, so a file is searchable by its words at
once; vectors are added later by the index step.

Each piece starts with a context header (design §4.2): the file, its revision and date, the slide and the subject, and
for a recording the codes said earlier, so a passage that only says "this unit" still carries "4490".
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.kg.service import link_content_stage1, reconcile_graph
from ffdrive.kg.store import clear_exact_code_mentions_for_contents
from ffdrive.processing.library import recording_document
from ffdrive.search.outbox import queue_contents
from ffdrive.core.words import _is_number, words_of
from ffdrive.processing.versions import diff_versions, without_template

MAX_PIECE_S = 180.0  # a longer stretch on one slide is split into several pieces, on sentence boundaries
MAX_PIECE_CHARS = 1500  # and so is one with more speech than this
DOCUMENT_KINDS = ("pdf", "pptx")
DATED = {"metadata": "from inside the file", "filename": "from its name",
         "file_mtime": "from when the file was last changed"}


def codes_of(text: str) -> list[str]:
    """The exact codes in a text, lower-cased: words of two characters or more with a digit and at most three
    letters, such as 4490, x9 or 115w. Sorted, each once."""
    return sorted({word for word in words_of(text) if len(word) >= 2 and _is_number(word)})


@dataclass(frozen=True)
class _Draft:
    slide_id: int | None
    page_number: int | None
    start_s: float | None
    end_s: float | None
    speaker: str | None
    slide_text: str
    spoken_text: str


def rebuild_pieces(catalogue: Catalogue, content_id: int) -> list[int]:
    """Build a content's pieces again from the catalogue, in one transaction, and queue them for the index. The old
    pieces are queued for removal first. Returns the new pieces' ids in order."""
    conn = catalogue.connection
    with catalogue.transaction():
        old = [row[0] for row in conn.execute("SELECT id FROM pieces WHERE content_id = %s", (content_id,))]
        catalogue.queue_removals(old)
        conn.execute("DELETE FROM pieces WHERE content_id = %s", (content_id,))
        kind = conn.execute("SELECT kind FROM contents WHERE id = %s", (content_id,)).fetchone()[0]
        drafts = _recording_drafts(catalogue, content_id) if kind == "recording" \
            else _document_drafts(catalogue, content_id)
        ids = _write(catalogue, content_id, kind, drafts)
        link_content_stage1(catalogue, content_id)
        refresh_superseded(catalogue, {content_id})
        queue_contents(catalogue, {content_id})
    return ids


def _document_drafts(catalogue: Catalogue, content_id: int) -> list[_Draft]:
    slides = [catalogue.get_slide(i) for i in catalogue.slides_of_source(content_id)]
    shown = without_template(slides)
    drafts = []
    for slide in slides:
        text = shown[slide.id]
        if slide.notes:
            text = f"{text}\n\nSpeaker notes: {slide.notes}" if text else f"Speaker notes: {slide.notes}"
        drafts.append(_Draft(slide.id, slide.page_number, None, None, None, text, ""))
    return drafts


def _recording_drafts(catalogue: Catalogue, recording_id: int) -> list[_Draft]:
    """One draft per section of the viewer, a long one split on sentence boundaries."""
    templates: dict[int, dict[int, str]] = {}  # the template-free text of each file's slides, by the file
    drafts = []
    for section in recording_document(catalogue, recording_id)["sections"]:
        slide_id, text, page = None, "", None
        if section["slide"] is not None:
            slide_id = section["slide"]["id"]
            slide = catalogue.get_slide(slide_id)
            if slide.origin_source_id not in templates:
                templates[slide.origin_source_id] = without_template(
                    [catalogue.get_slide(i) for i in catalogue.slides_of_source(slide.origin_source_id)])
            text = templates[slide.origin_source_id].get(slide_id, section["slide"]["text"])
            page = slide.page_number  # a page of a PDF or deck; None for a slide first seen in a recording
        for start, end, said in _split(section["start"], section["end"], section["sentences"]):
            speakers = Counter(s["speaker"] for s in said if s["speaker"])
            drafts.append(_Draft(slide_id, page, start, end, speakers.most_common(1)[0][0] if speakers else None,
                                 text, " ".join(s["text"] for s in said)))
    return drafts


def _split(start: float, end: float, said: list[dict]) -> list[tuple[float, float, list[dict]]]:
    """A section's sentences in consecutive groups of at most MAX_PIECE_S seconds and MAX_PIECE_CHARS characters,
    never cutting a sentence. The first group starts with the section and the last ends with it."""
    groups: list[list[dict]] = []
    for sentence in said:
        current = groups[-1] if groups else None
        if current is None or (sentence["end"] - current[0]["start"] > MAX_PIECE_S
                               or sum(len(s["text"]) + 1 for s in current) + len(sentence["text"]) > MAX_PIECE_CHARS):
            groups.append([sentence])
        else:
            current.append(sentence)
    if len(groups) <= 1:
        return [(start, end, said)]
    return [(start if i == 0 else group[0]["start"], end if i == len(groups) - 1 else groups[i + 1][0]["start"], group)
            for i, group in enumerate(groups)]


def _write(catalogue: Catalogue, content_id: int, kind: str, drafts: list[_Draft]) -> list[int]:
    return [catalogue.connection.execute(
        "INSERT INTO pieces (content_id, ordinal, slide_id, page_number, start_s, end_s, speaker, slide_text, "
        "spoken_text, resolved_text, exact_codes, source_date, date_source) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (content_id, ordinal, draft.slide_id, draft.page_number, draft.start_s, draft.end_s, draft.speaker,
         draft.slide_text, draft.spoken_text, *dated)).fetchone()[0]
        for ordinal, (draft, dated) in enumerate(zip(drafts, _dated(catalogue, content_id, kind, drafts)), start=1)]


def _dated(catalogue: Catalogue, content_id: int, kind: str,
           drafts: list[_Draft]) -> list[tuple[str, list[str], object, str]]:
    """Each draft's resolved text (its header, then its words), exact codes, own date and that date's source, from
    the content's files as the catalogue records them now."""
    name = catalogue.source(content_id).path.name
    revision, doc_date, date_source = catalogue.document_dates(content_id).get(content_id, (None, None, "unknown"))
    row = catalogue.connection.execute("SELECT doc_number FROM files WHERE content_id = %s AND doc_number IS NOT NULL "
                                       "ORDER BY id LIMIT 1", (content_id,)).fetchone()
    number = row[0] if row else None
    doc_number = number.lower() if number else None
    subject = next((first for d in drafts if (first := _first_line(d.slide_text))), Path(name).stem)
    carried: list[str] = []  # a recording's codes said earlier, carried until a piece names its own
    dated = []
    for draft in drafts:
        own = codes_of(f"{draft.slide_text}\n{draft.spoken_text}")
        codes = sorted(set(own) | set(codes_of(subject)) | ({doc_number} if doc_number else set()))
        header = _header(name, number, revision, doc_date, date_source, draft.slide_text, subject, carried)
        dated.append(("\n".join(part for part in (header, draft.slide_text, draft.spoken_text) if part), codes,
                      doc_date, date_source))
        if kind == "recording" and own:
            carried = own
    return dated


def refresh_headers(catalogue: Catalogue, content_ids: set[int]) -> int:
    """Write the headers, codes and dates of these contents' pieces again, after their files' document number,
    revision or date changed, and queue the contents whose pieces changed for the index. The pieces keep their ids,
    and so their search vectors. Returns how many pieces changed."""
    changed: set[int] = set()
    pieces_changed = 0
    for content_id in sorted(content_ids):
        pieces = catalogue.pieces_of(content_id)
        if not pieces:  # never processed: it has no pieces to change
            continue
        drafts = [_Draft(p.slide_id, p.page_number, p.start_s, p.end_s, p.speaker, p.slide_text, p.spoken_text)
                  for p in pieces]
        kind = catalogue.connection.execute("SELECT kind FROM contents WHERE id = %s", (content_id,)).fetchone()[0]
        for piece, dated in zip(pieces, _dated(catalogue, content_id, kind, drafts)):
            if dated != (piece.resolved_text, list(piece.exact_codes), piece.source_date, piece.date_source):
                catalogue.connection.execute(
                    "UPDATE pieces SET resolved_text = %s, exact_codes = %s, source_date = %s, date_source = %s "
                    "WHERE id = %s", (*dated, piece.id))
                changed.add(content_id)
                pieces_changed += 1
    if changed:
        clear_exact_code_mentions_for_contents(catalogue, changed)
        for cid in sorted(changed):
            link_content_stage1(catalogue, cid)
    queue_contents(catalogue, changed)
    return pieces_changed


def _header(name: str, number: str | None, revision: str | None, doc_date, date_source: str, slide_text: str,
            subject: str, carried: list[str]) -> str:
    parts = [f"File: {name}"] + ([f"Doc {number}"] if number else [])
    if revision:
        parts.append(f"Rev {revision}")
    if doc_date is not None:
        parts.append(f"Date: {doc_date:%Y-%m-%d}, {DATED.get(date_source, 'date of unknown source')}")
    if first := _first_line(slide_text):
        parts.append(f"Slide: {first}")
    if subject:
        parts.append(f"Subject: {subject}")
    if carried:
        parts.append(f"Earlier: {' '.join(carried)}")
    return "[" + " | ".join(parts) + "]"


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


# --- which pieces a newer version supersedes ---------------------------------------------------------------------------

def refresh_superseded(catalogue: Catalogue, content_ids: set[int] | None = None) -> int:
    """Mark again the document pieces a newer version changed or dropped, in the version groups of `content_ids`
    (every document when None). A document's next version is the nearest newer one that has pieces, walking past
    revisions that were only scanned; of two at the same distance, the later dated, then the higher id. A changed or
    unchanged slide points at its copy there, so a slide kept in a revision in between still leads to the newest one,
    and a removed slide is marked with no successor. Queues the pieces whose marks changed and returns how many."""
    conn = catalogue.connection
    newer_of: dict[int, set[int]] = defaultdict(set)
    neighbours: dict[int, set[int]] = defaultdict(set)
    for newer, older in conn.execute("SELECT newer_id, older_id FROM content_versions"):
        newer_of[older].add(newer)
        neighbours[newer].add(older)
        neighbours[older].add(newer)
    with_pieces = {row[0] for row in conn.execute(
        "SELECT DISTINCT p.content_id FROM pieces p JOIN contents c ON c.id = p.content_id WHERE c.kind = ANY(%s)",
        (list(DOCUMENT_KINDS),))}
    if content_ids is None:
        group = set(with_pieces)
    else:
        group, frontier = set(content_ids), list(content_ids)
        while frontier:
            for other in neighbours[frontier.pop()] - group:
                group.add(other)
                frontier.append(other)
    changed: list[int] = []
    for older in sorted(group & with_pieces):
        newer = _next_version(catalogue, older, newer_of, with_pieces)
        marks: dict[int, tuple[int | None, int | None]] = {}
        pieces = {p.slide_id: p for p in catalogue.pieces_of(older)}
        if newer is not None:
            newer_pieces = {p.slide_id: p.id for p in catalogue.pieces_of(newer)}
            for entry in diff_versions(catalogue, older, newer):
                piece = pieces.get(entry.older_slide_id) if entry.older_slide_id is not None else None
                if piece is not None and entry.change in ("changed", "unchanged"):  # unchanged: its copy there
                    marks[piece.id] = (newer, newer_pieces.get(entry.newer_slide_id))
                elif piece is not None and entry.change == "removed":
                    marks[piece.id] = (newer, None)
        for piece in pieces.values():
            wanted = marks.get(piece.id, (None, None))
            if (piece.superseded_in, piece.successor_id) != wanted:
                conn.execute("UPDATE pieces SET superseded_in = %s, successor_id = %s WHERE id = %s",
                             (*wanted, piece.id))
                changed.append(piece.id)
    if changed:
        with conn.cursor() as cursor:
            cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('upsert_piece', %s)", [(i,) for i in changed])
        reconcile_graph(catalogue)
    return len(changed)


def _next_version(catalogue: Catalogue, older: int, newer_of: dict[int, set[int]], with_pieces: set[int]) -> int | None:
    seen, level = {older}, set(newer_of[older]) - {older}
    while level:
        seen |= level
        found = [c for c in level if c in with_pieces]
        if found:
            return max(found, key=lambda c: (_when(catalogue, c), c))
        level = set().union(*(newer_of[c] for c in level)) - seen
    return None


def _when(catalogue: Catalogue, content_id: int) -> float:
    _, date, _ = catalogue.document_dates(content_id).get(content_id, (None, None, "unknown"))
    return date.timestamp() if date is not None else float("-inf")
