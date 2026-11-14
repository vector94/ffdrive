"""The catalogue: every file, slide, time span and sentence the app knows about, in PostgreSQL."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from ffdrive.core import db
from ffdrive.core.kinds import PAGED_KINDS
from ffdrive.core.words import words_of
from ffdrive.core.models import (PRESENT_STATES, FigureRecord, LinkedSentence, LogEntry, PackageMeta, PieceRecord,
                            ScreenKind, Sentence, SlideRecord, SlideSpan, SourceRecord)

APP_PLACE = "Added in the app"  # where files added through the app or `ffdrive process` live; not storage

TABLES = ("places", "contents", "files", "content_versions", "slides", "spans", "sentences", "steps", "process_log",
          "pieces", "piece_vectors", "outbox", "question_log", "figures", "cleanup_marks", "cleanup_history",
          "cleanup_bin", "settings", "recording_signatures", "recording_subclips", "file_openings", "relations",
          "content_chapters", "content_units", "chunk_store", "compressed_files", "compressed_chunks",
          "link_evidence", "piece_mentions", "thing_links", "thing_aliases", "things", "kg_audit_log")

_PIECE = ("SELECT id, content_id, ordinal, slide_id, page_number, start_s, end_s, speaker, slide_text, spoken_text, "
          "resolved_text, exact_codes, source_date, date_source, superseded_in, successor_id FROM pieces")

# The packages that can take their file's place: a recording's smaller version and a PDF's smaller copy. The others,
# such as a document's, point to the pages of the file, which stays.
_REPLACES_FILE = "(kind = 'recording' OR package_level IS NOT DISTINCT FROM 'pdf')"  # never NULL, so NOT works too

# A "source" is a content (one row per SHA-256) that was added for processing; its path is the one it was first added under.
_SOURCE = "SELECT c.id, c.kind, c.added_path, c.size_bytes, c.sha256 FROM contents c WHERE c.added_for_processing"


def _plain(value: object) -> object:
    """numpy numbers and paths as plain JSON values, for the processing log's data."""
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"{type(value).__name__} cannot be written as JSON")


_dumps = partial(json.dumps, default=_plain)


class SourceInUseError(Exception):
    """A file read page by page cannot be removed before the processed recordings that show its pages."""

    def __init__(self, source_id: int, users: list[str]):
        super().__init__(f"used by {', '.join(users)}")
        self.source_id = source_id
        self.users = users


class Catalogue:
    def __init__(self, conn: psycopg.Connection):
        self._conn = conn
        self._fingerprints: tuple[np.ndarray, np.ndarray] | None = None  # (slide ids, fingerprints)
        self._slide_summaries: tuple[tuple[int, int, int | None, str], ...] | None = None
        self._app_place_id: int | None = None

    @classmethod
    def connect(cls, url: str | None = None) -> Catalogue:
        """Connect without checking the tables; for use once `open` has made them."""
        return cls(db.connect(url))

    @classmethod
    def open(cls, url: str | None = None) -> Catalogue:
        """Connect to the database and make sure its tables exist."""
        catalogue = cls.connect(url)
        try:
            db.migrate(catalogue.connection)
        except BaseException:
            catalogue.close()
            raise
        return catalogue

    @property
    def connection(self) -> psycopg.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Everything written inside happens together, or not at all."""
        try:
            with self._conn.transaction():
                yield
        except BaseException:
            self._fingerprints = None
            self._slide_summaries = None
            self._app_place_id = None  # the place may have been made inside the transaction that was undone
            raise

    def own_table_bytes(self) -> int:
        """What the catalogue's own tables take on disk, indexes included."""
        row = self._conn.execute("SELECT COALESCE(sum(pg_total_relation_size(quote_ident(t))), 0)::bigint "
                                 "FROM unnest(%s::text[]) AS t", (list(TABLES),)).fetchone()
        return row[0]

    # --- sources -------------------------------------------------------------------------------

    def add_source(self, kind: Literal["pdf", "pptx", "document", "image", "recording"], path: Path, size_bytes: int,
                   sha256: str, details: dict | None = None) -> int:
        """Add a file for processing and return its content id. The same content at two paths is one id. `details`
        are what a scan would record of the file: its revision, document number, own date and that date's source."""
        details = details or {}
        with self.transaction():
            content_id = self._conn.execute(
                "INSERT INTO contents (sha256, kind, size_bytes, added_for_processing, added_path) "
                "VALUES (%s, %s, %s, TRUE, %s) ON CONFLICT (sha256) DO UPDATE SET added_for_processing = TRUE, "
                "kind = EXCLUDED.kind, "  # the name a content was first added under stays
                "added_path = CASE WHEN contents.added_for_processing THEN contents.added_path "
                "ELSE EXCLUDED.added_path END RETURNING id",
                (sha256, kind, size_bytes, str(path))).fetchone()[0]
            place_id = self._app_place()
            self._conn.execute(
                "INSERT INTO files (place_id, path, content_id, size_bytes, revision, doc_number, doc_date, date_source) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (place_id, path) DO UPDATE SET content_id = EXCLUDED.content_id, "
                "size_bytes = EXCLUDED.size_bytes, state = 'active', revision = EXCLUDED.revision, "
                "doc_number = EXCLUDED.doc_number, doc_date = EXCLUDED.doc_date, date_source = EXCLUDED.date_source",
                (place_id, str(path), content_id, size_bytes, details.get("revision"), details.get("doc_number"),
                 details.get("doc_date"), details.get("date_source", "unknown")))
        return content_id

    def _app_place(self) -> int:
        """The id of the app place, made on first use."""
        if self._app_place_id is None:
            self._conn.execute("INSERT INTO places (name, kind) VALUES (%s, 'app') ON CONFLICT DO NOTHING",
                               (APP_PLACE,))
            row = self._conn.execute("SELECT id FROM places WHERE name = %s AND kind = 'app'", (APP_PLACE,)).fetchone()
            if row is None:
                raise RuntimeError(f"a place named \"{APP_PLACE}\" already exists and is not the app's place; "
                                   "rename it")
            self._app_place_id = row[0]
        return self._app_place_id

    def find_source_by_sha256(self, sha256: str) -> int | None:
        row = self._conn.execute("SELECT id FROM contents WHERE sha256 = %s AND added_for_processing",
                                 (sha256,)).fetchone()
        return row[0] if row else None

    def sources(self) -> list[SourceRecord]:
        """Every file added for processing, oldest first."""
        rows = self._conn.execute(_SOURCE + " ORDER BY c.id").fetchall()
        return [SourceRecord(r[0], r[1], Path(r[2]), r[3], r[4]) for r in rows]

    def place_names_by_content(self, content_id: int | None = None) -> dict[int, list[str]]:
        """For each content, or the one given, the names of the places holding a present copy of it, by name. A file
        added in the app is in the app's own place."""
        rows = self._conn.execute(
            "SELECT DISTINCT f.content_id, p.name FROM files f JOIN places p ON p.id = f.place_id "
            "WHERE f.content_id IS NOT NULL AND f.state = ANY(%s) AND (%s::bigint IS NULL OR f.content_id = %s) "
            "ORDER BY p.name", (list(PRESENT_STATES), content_id, content_id)).fetchall()
        names: dict[int, list[str]] = {}
        for content_id, name in rows:
            names.setdefault(content_id, []).append(name)
        return names

    def source(self, source_id: int) -> SourceRecord:
        row = self._conn.execute(_SOURCE + " AND c.id = %s", (source_id,)).fetchone()
        if row is None:
            raise KeyError(source_id)
        return SourceRecord(row[0], row[1], Path(row[2]), row[3], row[4])

    def users_of(self, source_id: int) -> list[int]:
        """The other recordings that show slides this file showed first."""
        return [r[0] for r in self._conn.execute(
            "SELECT DISTINCT spans.content_id FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE slides.origin_content_id = %s AND spans.content_id != %s ORDER BY spans.content_id",
            (source_id, source_id)).fetchall()]

    def delete_source(self, source_id: int) -> list[Path]:
        """Remove a file and everything processing it added to the catalogue.

        A slide another recording still shows stays, and passes to that recording. A file read page by page (a PDF, a
        deck, a document or a picture) whose pages a recording shows is refused with SourceInUseError. Returns the
        pictures no one uses any more: those of the slides removed, and the embedded pictures no other file uses.
        The versions next to it are marked again by whoever deletes it (processing.library.delete_results).
        """
        kind = self.source(source_id).kind
        users = self.users_of(source_id)
        if kind in PAGED_KINDS and users:
            raise SourceInUseError(source_id, [self.source_path(u).name for u in users])
        with self.transaction():
            self._drop_pieces(source_id)
            self._give_back_uses(source_id)
            figures = [path for (path,) in self._conn.execute(
                "SELECT DISTINCT image_path FROM figures WHERE content_id = %s", (source_id,)).fetchall()]
            for table in ("spans", "sentences", "steps", "process_log", "figures"):  # the log goes with the results
                self._conn.execute(f"DELETE FROM {table} WHERE content_id = %s", (source_id,))
            shared = {path for (path,) in self._conn.execute(
                "SELECT DISTINCT image_path FROM figures WHERE image_path = ANY(%s)", (figures,)).fetchall()}
            for (slide_id,) in self._conn.execute("SELECT id FROM slides WHERE origin_content_id = %s",
                                                  (source_id,)).fetchall():
                heir = self._conn.execute("SELECT content_id FROM spans WHERE slide_id = %s ORDER BY content_id "
                                          "LIMIT 1", (slide_id,)).fetchone()
                if heir:  # the heir was counted as a user; now it is the origin
                    self._conn.execute("UPDATE slides SET origin_content_id = %s, use_count = use_count - 1 "
                                       "WHERE id = %s", (heir[0], slide_id))
            gone = self._conn.execute("SELECT image_path FROM slides WHERE origin_content_id = %s",
                                      (source_id,)).fetchall()
            self._conn.execute("DELETE FROM slides WHERE origin_content_id = %s", (source_id,))
            self._conn.execute("UPDATE contents SET added_for_processing = FALSE, added_path = NULL, "
                               "package_uri = NULL, package_bytes = NULL, package_level = NULL, "
                               "motion_warning = FALSE WHERE id = %s", (source_id,))
            self._conn.execute(
                "UPDATE recording_subclips SET extraction_verified = FALSE, "
                "block_reason = 'waiting for parent recording to be processed and verified first' "
                "WHERE parent_content_id = %s",
                (source_id,),
            )
            self._conn.execute("DELETE FROM files WHERE content_id = %s AND place_id IN "
                               "(SELECT id FROM places WHERE kind = 'app')", (source_id,))
            if self._conn.execute("SELECT 1 FROM files WHERE content_id = %s LIMIT 1", (source_id,)).fetchone() is None:
                self._conn.execute("DELETE FROM content_versions WHERE newer_id = %s OR older_id = %s",
                                   (source_id, source_id))
                self._conn.execute("DELETE FROM contents WHERE id = %s", (source_id,))
        self._fingerprints = None
        self._slide_summaries = None
        return [Path(p) for (p,) in gone if p] + [Path(p) for p in figures if p not in shared]

    def _drop_pieces(self, content_id: int) -> None:
        """Delete a content's pieces, and queue their removal from the search index."""
        self.queue_removals([row[0] for row in self._conn.execute("SELECT id FROM pieces WHERE content_id = %s",
                                                                  (content_id,))])
        self._conn.execute("DELETE FROM pieces WHERE content_id = %s", (content_id,))

    def queue_removals(self, piece_ids: Iterable[int]) -> int:
        """Queue pieces that are about to be deleted, so the search index drops them too. Returns the rows queued."""
        ids = sorted(set(piece_ids))
        if not ids:
            return 0
        with self._conn.cursor() as cursor:
            cursor.executemany("INSERT INTO outbox (op, piece_id) VALUES ('delete_piece', %s)", [(i,) for i in ids])
        return len(ids)

    def version_neighbours(self, content_id: int) -> set[int]:
        """The contents linked to this one as a newer or an older version of it."""
        return {row[0] for row in self._conn.execute(
            "SELECT newer_id FROM content_versions WHERE older_id = %s "
            "UNION SELECT older_id FROM content_versions WHERE newer_id = %s", (content_id, content_id))}

    def pieces_of(self, content_id: int) -> list[PieceRecord]:
        """A content's pieces, in order."""
        return [PieceRecord(*row) for row in self._conn.execute(_PIECE + " WHERE content_id = %s ORDER BY ordinal",
                                                                (content_id,))]

    def get_piece(self, piece_id: int) -> PieceRecord:
        row = self._conn.execute(_PIECE + " WHERE id = %s", (piece_id,)).fetchone()
        if row is None:
            raise KeyError(piece_id)
        return PieceRecord(*row)

    def source_path(self, source_id: int) -> Path:
        return self.source(source_id).path

    def set_package(self, content_id: int, package_dir: Path, package_bytes: int, *, level: str | None = None,
                    motion_warning: bool = False) -> None:
        """Remember where a content's smaller version is, how big it is, what kind it is (A or B for a recording, pdf
        for a PDF's smaller copy) and whether it warns of continuous motion."""
        self._conn.execute("UPDATE contents SET package_uri = %s, package_bytes = %s, package_level = %s, "
                           "motion_warning = %s WHERE id = %s",
                           (str(package_dir), package_bytes, level, motion_warning, content_id))

    def document_dates(self, content_id: int | None = None) -> dict[int, tuple[str | None, datetime | None, str]]:
        """For each content, or the one given: the revision, own date and that date's source of its best-dated file,
        a date from inside the file first, then from a name, then a modified time; between two as good, a copy in a
        scanned place before one added in the app, whose copy may be newer than the file."""
        rows = self._conn.execute(
            "SELECT DISTINCT ON (f.content_id) f.content_id, f.revision, f.doc_date, f.date_source FROM files f "
            "JOIN places p ON p.id = f.place_id WHERE f.content_id IS NOT NULL AND f.state = ANY(%s) "
            "AND (%s::bigint IS NULL OR f.content_id = %s) ORDER BY f.content_id, "
            "CASE f.date_source WHEN 'metadata' THEN 0 WHEN 'filename' THEN 1 WHEN 'file_mtime' THEN 2 ELSE 3 END, "
            "p.kind = 'app', f.path", (list(PRESENT_STATES), content_id, content_id)).fetchall()
        return {row[0]: (row[1], row[2], row[3]) for row in rows}

    def motion_warnings(self, content_id: int | None = None) -> set[int]:
        """The recordings, or the one given, that show continuous motion."""
        return {row[0] for row in self._conn.execute(
            "SELECT id FROM contents WHERE motion_warning AND (%s::bigint IS NULL OR id = %s)",
            (content_id, content_id))}

    def kept_shas(self) -> set[str]:
        """The SHA-256 of every content a file present holds, or the library holds."""
        return {row[0] for row in self._conn.execute(
            "SELECT c.sha256 FROM contents c WHERE c.added_for_processing OR EXISTS ("
            "  SELECT 1 FROM files f WHERE f.content_id = c.id AND f.state = ANY(%s))", (list(PRESENT_STATES),))}

    def in_library(self, content_ids: list[int]) -> set[int]:
        """Those of these contents that were added for processing, so the library can open them."""
        return {row[0] for row in self._conn.execute(
            "SELECT id FROM contents WHERE added_for_processing AND id = ANY(%s)", (content_ids,))}

    def set_motion_warning(self, content_id: int, warning: bool) -> None:
        """Remember whether a recording shows continuous motion that still slides may miss."""
        self._conn.execute("UPDATE contents SET motion_warning = %s WHERE id = %s", (warning, content_id))

    def motion_warning(self, content_id: int) -> bool:
        row = self._conn.execute("SELECT motion_warning FROM contents WHERE id = %s", (content_id,)).fetchone()
        return bool(row and row[0])

    def package_meta(self, content_id: int) -> PackageMeta | None:
        """A content's smaller version, or None when it has none."""
        row = self._conn.execute("SELECT package_uri, package_bytes, package_level, motion_warning FROM contents "
                                 "WHERE id = %s", (content_id,)).fetchone()
        return PackageMeta(Path(row[0]), row[1], row[2], row[3]) if row and row[0] is not None else None

    def kept_for(self, content_ids: list[int]) -> tuple[set[Path], set[str]]:
        """What ffdrive keeps on disk for these contents: the pictures of the slides they show or first showed, their
        speaker thumbnails and the figures taken from them, by path; and the SHA-256 of each file read page by page
        whose page pictures serve them, their own or one whose pages they show."""
        pictures = self._conn.execute(
            "SELECT image_path FROM slides WHERE image_path IS NOT NULL AND (origin_content_id = ANY(%(ids)s) "
            "OR id IN (SELECT slide_id FROM spans WHERE content_id = ANY(%(ids)s) AND slide_id IS NOT NULL)) "
            "UNION SELECT thumbnail FROM spans WHERE thumbnail IS NOT NULL AND content_id = ANY(%(ids)s) "
            "UNION SELECT image_path FROM figures WHERE content_id = ANY(%(ids)s)",
            {"ids": content_ids}).fetchall()
        paged = self._conn.execute(
            "SELECT sha256 FROM contents WHERE kind = ANY(%(paged)s) AND (id = ANY(%(ids)s) OR id IN ("
            "SELECT slides.origin_content_id FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE spans.content_id = ANY(%(ids)s) AND slides.page_number IS NOT NULL))",
            {"ids": content_ids, "paged": list(PAGED_KINDS)}).fetchall()
        return {Path(path) for (path,) in pictures}, {sha256 for (sha256,) in paged}

    def repeated_pictures(self, content_ids: list[int]) -> list[tuple[Path, int]]:
        """The pictures of slides that more than one of these contents shows or first showed, each with how many of
        them do. Files that are not among them, such as files only added in the app, are not counted."""
        return [(Path(path), uses) for path, uses in self._conn.execute(
            "SELECT s.image_path, count(DISTINCT holder) FROM slides s "
            "CROSS JOIN LATERAL (SELECT s.origin_content_id AS holder UNION "
            "SELECT sp.content_id FROM spans sp WHERE sp.slide_id = s.id) holders "
            "WHERE s.image_path IS NOT NULL AND holder = ANY(%(ids)s) "
            "GROUP BY s.id, s.image_path HAVING count(DISTINCT holder) > 1", {"ids": content_ids}).fetchall()]

    def package_sizes(self) -> dict[int, int]:
        """The size of every package that can take its file's place, by content: a recording's smaller version, and
        a PDF's smaller copy. One query, however many files share them. Other packages, such as a document's, only
        point to the file's pages, so the file stays; own_package_bytes counts those."""
        return dict(self._conn.execute(
            f"SELECT id, package_bytes FROM contents WHERE package_uri IS NOT NULL AND {_REPLACES_FILE}").fetchall())

    def own_package_bytes(self, content_ids: list[int]) -> int:
        """What the packages of these contents that cannot take their file's place take together. The file stays,
        so they are ffdrive's own data. Every package is counted either here or in package_sizes, never in both."""
        return self._conn.execute(
            "SELECT COALESCE(sum(package_bytes), 0)::bigint FROM contents "
            f"WHERE id = ANY(%s) AND package_uri IS NOT NULL AND NOT {_REPLACES_FILE}", (content_ids,)).fetchone()[0]

    def package_of(self, content_id: int) -> tuple[Path, int] | None:
        row = self._conn.execute("SELECT package_uri, package_bytes FROM contents WHERE id = %s",
                                 (content_id,)).fetchone()
        return (Path(row[0]), row[1]) if row and row[0] is not None else None

    # --- slides --------------------------------------------------------------------------------

    def add_slide(self, origin_source_id: int, phash: int, text: str, page_number: int | None = None,
                  image_path: Path | None = None, notes: str = "") -> int:
        """Add a slide and return its id. `page_number` is its page or slide number in a PDF or a deck; `notes` are a
        deck slide's speaker notes."""
        slide_id = self._conn.execute(
            "INSERT INTO slides (origin_content_id, page_number, image_path, phash, text, notes) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (origin_source_id, page_number, str(image_path) if image_path else None, f"{phash:016x}",
             text, notes)).fetchone()[0]
        self._fingerprints = None
        self._slide_summaries = None
        return slide_id

    def set_slide_image(self, slide_id: int, image_path: Path) -> None:
        self._conn.execute("UPDATE slides SET image_path = %s WHERE id = %s", (str(image_path), slide_id))

    def get_slide(self, slide_id: int) -> SlideRecord:
        row = self._conn.execute(
            "SELECT id, origin_content_id, page_number, image_path, phash, text, use_count, read_text, unread_share, "
            "notes FROM slides WHERE id = %s", (slide_id,)).fetchone()
        if row is None:
            raise KeyError(slide_id)
        return SlideRecord(id=row[0], origin_source_id=row[1], page_number=row[2],
                           image_path=Path(row[3]) if row[3] else None, phash=int(row[4], 16), text=row[5],
                           use_count=row[6], read_text=row[7], unread_share=row[8], notes=row[9])

    def set_reading(self, slide_id: int, read_text: str, unread_share: float) -> None:
        """Keep a slide's closer reading, and how much of what is drawn on it that reading leaves out."""
        self._conn.execute("UPDATE slides SET read_text = %s, unread_share = %s WHERE id = %s",
                           (read_text, unread_share, slide_id))

    def partly_read_counts(self, threshold: float, content_id: int | None = None) -> dict[int, int]:
        """For each recording, or the one given, how many of the slides it shows are only partly read."""
        return dict(self._conn.execute(
            "SELECT spans.content_id, count(DISTINCT slides.id) FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE slides.unread_share >= %s AND (%s::bigint IS NULL OR spans.content_id = %s) "
            "GROUP BY spans.content_id", (threshold, content_id, content_id)).fetchall())

    def slides_of_source(self, source_id: int) -> list[int]:
        rows = self._conn.execute("SELECT id FROM slides WHERE origin_content_id = %s ORDER BY page_number, id",
                                  (source_id,)).fetchall()
        return [r[0] for r in rows]

    # --- figures -------------------------------------------------------------------------------

    def add_figure(self, content_id: int, page_number: int, image_path: Path, width: int, height: int,
                   bbox: tuple[float, float, float, float]) -> int:
        """Remember a picture embedded in a document's page, and where it sits on the page."""
        return self._conn.execute(
            "INSERT INTO figures (content_id, page_number, image_path, width, height, bbox) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (content_id, page_number, str(image_path), width, height, list(bbox))).fetchone()[0]

    def figures_of(self, content_id: int) -> list[FigureRecord]:
        """A file's embedded pictures, by page, and on a page in the order they were found."""
        rows = self._conn.execute(
            "SELECT id, content_id, page_number, image_path, width, height, bbox FROM figures "
            "WHERE content_id = %s ORDER BY page_number, id", (content_id,)).fetchall()
        return [FigureRecord(r[0], r[1], r[2], Path(r[3]), r[4], r[5], tuple(r[6])) for r in rows]

    def find_slides_by_fingerprint(self, phash: int, max_distance: int) -> list[tuple[int, int]]:
        """Every slide within `max_distance` bits, closest first. Compares all fingerprints, so none is missed."""
        ids, values = self._all_fingerprints()
        if ids.size == 0:
            return []
        distances = np.bitwise_count(values ^ np.uint64(phash))
        hits = np.flatnonzero(distances <= max_distance)
        found = sorted((int(distances[i]), int(ids[i])) for i in hits)
        return [(slide_id, distance) for distance, slide_id in found]

    def find_slides_by_words(self, text: str, limit: int = 12) -> list[int]:
        """Candidate slides sharing distinctive words with `text`, ordered by word overlap."""
        words = words_of(text)
        distinctive = sorted({w for w in words if len(w) >= 4}, key=len, reverse=True)[:24]
        if not distinctive:
            return []
        ts_query = " | ".join(f"'{w}'" for w in distinctive)
        rows = self._conn.execute(
            "SELECT id, text FROM slides WHERE text <> '' "
            "AND to_tsvector('simple', lower(text)) @@ to_tsquery('simple', %s)",
            (ts_query,),
        ).fetchall()
        if not rows:
            return []
        bag = Counter(words)
        scored: list[tuple[float, int, int]] = []
        for slide_id, slide_text in rows:
            slide_words = words_of(slide_text)
            if not slide_words:
                continue
            shared = sum((bag & Counter(slide_words)).values())
            if shared == 0:
                continue
            containment = shared / len(slide_words)
            scored.append((containment, shared, -int(slide_id)))
        scored.sort(reverse=True)
        return [-neg_id for _, _, neg_id in scored[:limit]]

    def _all_fingerprints(self) -> tuple[np.ndarray, np.ndarray]:
        if self._fingerprints is None:
            rows = self._conn.execute("SELECT id, phash FROM slides").fetchall()
            self._fingerprints = (np.array([r[0] for r in rows], dtype=np.int64),
                                  np.array([int(r[1], 16) for r in rows], dtype=np.uint64))
        return self._fingerprints

    def slide_summaries(self) -> tuple[tuple[int, int, int | None, str], ...]:
        """Every slide's `(id, phash, page_number, text)`, cached until slides change."""
        if self._slide_summaries is None:
            rows = self._conn.execute("SELECT id, phash, page_number, text FROM slides").fetchall()
            self._slide_summaries = tuple((int(r[0]), int(r[1], 16), r[2], r[3]) for r in rows)
        return self._slide_summaries

    # --- spans and sentences -------------------------------------------------------------------

    def add_span(self, recording_id: int, span: SlideSpan) -> None:
        if span.slide_id is not None:
            origin = self._conn.execute("SELECT origin_content_id FROM slides WHERE id = %s",
                                        (span.slide_id,)).fetchone()[0]
            already = self._conn.execute("SELECT 1 FROM spans WHERE content_id = %s AND slide_id = %s LIMIT 1",
                                         (recording_id, span.slide_id)).fetchone()
            if origin != recording_id and not already:
                self._conn.execute("UPDATE slides SET use_count = use_count + 1 WHERE id = %s", (span.slide_id,))
        self._conn.execute(
            "INSERT INTO spans (content_id, slide_id, kind, start_s, end_s, thumbnail) VALUES (%s, %s, %s, %s, %s, %s)",
            (recording_id, span.slide_id, str(span.kind), span.start_s, span.end_s,
             str(span.thumbnail) if span.thumbnail else None))

    def spans_for(self, recording_id: int) -> list[SlideSpan]:
        rows = self._conn.execute(
            "SELECT slide_id, kind, start_s, end_s, thumbnail FROM spans WHERE content_id = %s ORDER BY start_s, id",
            (recording_id,)).fetchall()
        return [SlideSpan(r[0], ScreenKind(r[1]), r[2], r[3], Path(r[4]) if r[4] else None) for r in rows]

    def save_spans(self, recording_id: int, spans: list[SlideSpan]) -> None:
        """Replace all of a recording's time spans at once, keeping the use counts right."""
        with self.transaction():
            self._give_back_uses(recording_id)
            self._conn.execute("DELETE FROM spans WHERE content_id = %s", (recording_id,))
            for span in spans:
                self.add_span(recording_id, span)

    def save_sentences(self, recording_id: int, linked: list[LinkedSentence]) -> None:
        with self.transaction():
            self._conn.execute("DELETE FROM sentences WHERE content_id = %s", (recording_id,))
            with self._conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO sentences (content_id, start_s, end_s, text, unsure, speaker, slide_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    [(recording_id, ls.sentence.start_s, ls.sentence.end_s, ls.sentence.text, ls.sentence.unsure,
                      ls.sentence.speaker, ls.slide_id) for ls in linked])

    def sentences_for(self, recording_id: int) -> list[LinkedSentence]:
        rows = self._conn.execute(
            "SELECT start_s, end_s, text, unsure, speaker, slide_id FROM sentences WHERE content_id = %s "
            "ORDER BY start_s, id", (recording_id,)).fetchall()
        return [LinkedSentence(Sentence(r[0], r[1], r[2], bool(r[3]), r[4]), r[5]) for r in rows]

    def clear_recording_results(self, recording_id: int) -> None:
        """Undo everything processing this recording added, so it can be processed again."""
        with self.transaction():
            self._drop_pieces(recording_id)
            self._give_back_uses(recording_id)
            self._conn.execute("DELETE FROM spans WHERE content_id = %s", (recording_id,))
            self._conn.execute("DELETE FROM sentences WHERE content_id = %s", (recording_id,))
            # Slides first seen in this recording go too, unless another recording now uses them.
            self._conn.execute(
                "DELETE FROM slides WHERE origin_content_id = %s "
                "AND id NOT IN (SELECT slide_id FROM spans WHERE slide_id IS NOT NULL) "
                "AND id NOT IN (SELECT slide_id FROM sentences WHERE slide_id IS NOT NULL)", (recording_id,))
            self._conn.execute(
                "UPDATE recording_subclips SET extraction_verified = FALSE, "
                "block_reason = 'waiting for parent recording to be processed and verified first' "
                "WHERE parent_content_id = %s",
                (recording_id,),
            )
        self._fingerprints = None
        self._slide_summaries = None

    def _give_back_uses(self, recording_id: int) -> None:
        """Take this recording off the use count of every slide it uses that another file first showed."""
        used = self._conn.execute(
            "SELECT DISTINCT spans.slide_id FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE spans.content_id = %s AND slides.origin_content_id != %s", (recording_id, recording_id)).fetchall()
        for (slide_id,) in used:
            self._conn.execute("UPDATE slides SET use_count = use_count - 1 WHERE id = %s", (slide_id,))

    # --- steps ---------------------------------------------------------------------------------

    def mark_step_done(self, recording_id: int, step: str) -> None:
        self._conn.execute("INSERT INTO steps (content_id, step) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                           (recording_id, step))

    def step_done(self, recording_id: int, step: str) -> bool:
        return self._conn.execute("SELECT 1 FROM steps WHERE content_id = %s AND step = %s",
                                  (recording_id, step)).fetchone() is not None

    def clear_steps(self, recording_id: int) -> None:
        self._conn.execute("DELETE FROM steps WHERE content_id = %s", (recording_id,))

    # --- the processing log --------------------------------------------------------------------

    def log(self, content_id: int, run_id: str, step: str, event: str, message: str, data: dict | None = None) -> None:
        """Write one entry to the processing log: what a step decided, as a plain line, with the numbers behind it."""
        self._conn.execute(
            "INSERT INTO process_log (content_id, run_id, step, event, message, data) VALUES (%s, %s, %s, %s, %s, %s)",
            (content_id, run_id, step, event, message, Jsonb(data or {}, dumps=_dumps)))

    def clear_log(self, content_id: int, *, run_id: str | None = None, steps: list[str] | None = None) -> None:
        """Forget a file's processing log: all of it, or one run's entries for the steps given."""
        self._conn.execute(
            "DELETE FROM process_log WHERE content_id = %s AND (%s::text IS NULL OR run_id = %s) "
            "AND (%s::text[] IS NULL OR step = ANY(%s))", (content_id, run_id, run_id, steps, steps))

    def last_run_id(self, content_id: int) -> str | None:
        row = self._conn.execute("SELECT run_id FROM process_log WHERE content_id = %s ORDER BY id DESC LIMIT 1",
                                 (content_id,)).fetchone()
        return row[0] if row else None

    def last_run_log(self, content_id: int) -> list[LogEntry]:
        """The latest run's entries, in the order written; [] for a file processed before the log existed."""
        run_id = self.last_run_id(content_id)
        if run_id is None:
            return []
        rows = self._conn.execute(
            "SELECT run_id, at, step, event, message, data FROM process_log WHERE content_id = %s AND run_id = %s "
            "ORDER BY id", (content_id, run_id)).fetchall()
        return [LogEntry(*row) for row in rows]
