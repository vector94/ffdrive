"""The catalogue: every file, slide, time span and sentence the app knows about, in one SQLite file."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import numpy as np

from slimstore.models import LinkedSentence, ScreenKind, Sentence, SlideRecord, SlideSpan, SourceRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('pdf','recording')),
  path TEXT NOT NULL, size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, UNIQUE (path, sha256));
CREATE TABLE IF NOT EXISTS slides (id INTEGER PRIMARY KEY, origin_source_id INTEGER NOT NULL REFERENCES sources(id),
  page_number INTEGER, image_path TEXT, phash TEXT NOT NULL, text TEXT NOT NULL,
  use_count INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS spans (id INTEGER PRIMARY KEY, recording_id INTEGER NOT NULL REFERENCES sources(id),
  slide_id INTEGER REFERENCES slides(id), kind TEXT NOT NULL, start_s REAL NOT NULL, end_s REAL NOT NULL,
  thumbnail TEXT);
CREATE TABLE IF NOT EXISTS sentences (id INTEGER PRIMARY KEY, recording_id INTEGER NOT NULL REFERENCES sources(id),
  start_s REAL NOT NULL, end_s REAL NOT NULL, text TEXT NOT NULL, unsure INTEGER NOT NULL,
  speaker TEXT, slide_id INTEGER REFERENCES slides(id));
CREATE TABLE IF NOT EXISTS steps (recording_id INTEGER NOT NULL REFERENCES sources(id), step TEXT NOT NULL,
  PRIMARY KEY (recording_id, step));
"""


class SourceInUseError(Exception):
    """A PDF whose pages processed recordings point to cannot be removed before those recordings."""

    def __init__(self, source_id: int, users: list[str]):
        super().__init__(f"used by {', '.join(users)}")
        self.source_id = source_id
        self.users = users


class Catalogue:
    def __init__(self, db: sqlite3.Connection):
        self._db = db
        self._fingerprints: tuple[np.ndarray, np.ndarray] | None = None  # (slide ids, fingerprints)

    @classmethod
    def open(cls, db_path: Path) -> Catalogue:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(db_path, isolation_level=None, timeout=30)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")  # the app's pages read while processing writes
        db.executescript(SCHEMA)
        return cls(db)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Everything written inside happens together, or not at all."""
        self._db.execute("BEGIN")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            self._fingerprints = None
            raise
        self._db.execute("COMMIT")

    # --- sources -------------------------------------------------------------------------------

    def add_source(self, kind: Literal["pdf", "recording"], path: Path, size_bytes: int, sha256: str) -> int:
        row = self._db.execute("SELECT id FROM sources WHERE path = ? AND sha256 = ?", (str(path), sha256)).fetchone()
        if row:
            return row[0]
        cur = self._db.execute("INSERT INTO sources (kind, path, size_bytes, sha256) VALUES (?, ?, ?, ?)",
                               (kind, str(path), size_bytes, sha256))
        return cur.lastrowid

    def find_source_by_sha256(self, sha256: str) -> int | None:
        row = self._db.execute("SELECT id FROM sources WHERE sha256 = ? ORDER BY id LIMIT 1", (sha256,)).fetchone()
        return row[0] if row else None

    def sources(self) -> list[SourceRecord]:
        """Every file in the catalogue, oldest first."""
        rows = self._db.execute("SELECT id, kind, path, size_bytes, sha256 FROM sources ORDER BY id").fetchall()
        return [SourceRecord(r[0], r[1], Path(r[2]), r[3], r[4]) for r in rows]

    def source(self, source_id: int) -> SourceRecord:
        for src in self.sources():
            if src.id == source_id:
                return src
        raise KeyError(source_id)

    def users_of(self, source_id: int) -> list[int]:
        """The other recordings that show slides this file showed first."""
        return [r[0] for r in self._db.execute(
            "SELECT DISTINCT spans.recording_id FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE slides.origin_source_id = ? AND spans.recording_id != ? ORDER BY spans.recording_id",
            (source_id, source_id)).fetchall()]

    def delete_source(self, source_id: int) -> list[Path]:
        """Remove a file and everything processing it added to the catalogue.

        A slide another recording still shows stays, and passes to that recording. A PDF whose pages a
        recording shows is refused with SourceInUseError. Returns the pictures of the slides removed.
        """
        kind = self.source(source_id).kind
        users = self.users_of(source_id)
        if kind == "pdf" and users:
            raise SourceInUseError(source_id, [self.source_path(u).name for u in users])
        with self.transaction():
            self._give_back_uses(source_id)
            for table in ("spans", "sentences", "steps"):
                self._db.execute(f"DELETE FROM {table} WHERE recording_id = ?", (source_id,))
            for (slide_id,) in self._db.execute("SELECT id FROM slides WHERE origin_source_id = ?",
                                                (source_id,)).fetchall():
                heir = self._db.execute("SELECT recording_id FROM spans WHERE slide_id = ? ORDER BY recording_id "
                                        "LIMIT 1", (slide_id,)).fetchone()
                if heir:  # the heir was counted as a user; now it is the origin
                    self._db.execute("UPDATE slides SET origin_source_id = ?, use_count = use_count - 1 WHERE id = ?",
                                     (heir[0], slide_id))
            gone = self._db.execute("SELECT image_path FROM slides WHERE origin_source_id = ?", (source_id,)).fetchall()
            self._db.execute("DELETE FROM slides WHERE origin_source_id = ?", (source_id,))
            self._db.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        self._fingerprints = None
        return [Path(p) for (p,) in gone if p]

    def source_path(self, source_id: int) -> Path:
        return Path(self._db.execute("SELECT path FROM sources WHERE id = ?", (source_id,)).fetchone()[0])

    # --- slides --------------------------------------------------------------------------------

    def add_slide(self, origin_source_id: int, phash: int, text: str, page_number: int | None = None,
                  image_path: Path | None = None) -> int:
        cur = self._db.execute(
            "INSERT INTO slides (origin_source_id, page_number, image_path, phash, text) VALUES (?, ?, ?, ?, ?)",
            (origin_source_id, page_number, str(image_path) if image_path else None, f"{phash:016x}", text))
        self._fingerprints = None
        return cur.lastrowid

    def set_slide_image(self, slide_id: int, image_path: Path) -> None:
        self._db.execute("UPDATE slides SET image_path = ? WHERE id = ?", (str(image_path), slide_id))

    def get_slide(self, slide_id: int) -> SlideRecord:
        row = self._db.execute(
            "SELECT id, origin_source_id, page_number, image_path, phash, text, use_count FROM slides WHERE id = ?",
            (slide_id,)).fetchone()
        if row is None:
            raise KeyError(slide_id)
        return SlideRecord(id=row[0], origin_source_id=row[1], page_number=row[2],
                           image_path=Path(row[3]) if row[3] else None, phash=int(row[4], 16), text=row[5],
                           use_count=row[6])

    def slides_of_source(self, source_id: int) -> list[int]:
        rows = self._db.execute("SELECT id FROM slides WHERE origin_source_id = ? ORDER BY page_number, id",
                                (source_id,)).fetchall()
        return [r[0] for r in rows]

    def find_slides_by_fingerprint(self, phash: int, max_distance: int) -> list[tuple[int, int]]:
        """Every slide within `max_distance` bits, closest first. Compares all fingerprints, so none is missed."""
        ids, values = self._all_fingerprints()
        if ids.size == 0:
            return []
        distances = np.bitwise_count(values ^ np.uint64(phash))
        hits = np.flatnonzero(distances <= max_distance)
        found = sorted((int(distances[i]), int(ids[i])) for i in hits)
        return [(slide_id, distance) for distance, slide_id in found]

    def _all_fingerprints(self) -> tuple[np.ndarray, np.ndarray]:
        if self._fingerprints is None:
            rows = self._db.execute("SELECT id, phash FROM slides").fetchall()
            self._fingerprints = (np.array([r[0] for r in rows], dtype=np.int64),
                                  np.array([int(r[1], 16) for r in rows], dtype=np.uint64))
        return self._fingerprints

    # --- spans and sentences -------------------------------------------------------------------

    def add_span(self, recording_id: int, span: SlideSpan) -> None:
        if span.slide_id is not None:
            origin = self._db.execute("SELECT origin_source_id FROM slides WHERE id = ?", (span.slide_id,)).fetchone()[0]
            already = self._db.execute("SELECT 1 FROM spans WHERE recording_id = ? AND slide_id = ? LIMIT 1",
                                       (recording_id, span.slide_id)).fetchone()
            if origin != recording_id and not already:
                self._db.execute("UPDATE slides SET use_count = use_count + 1 WHERE id = ?", (span.slide_id,))
        self._db.execute(
            "INSERT INTO spans (recording_id, slide_id, kind, start_s, end_s, thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
            (recording_id, span.slide_id, str(span.kind), span.start_s, span.end_s,
             str(span.thumbnail) if span.thumbnail else None))

    def spans_for(self, recording_id: int) -> list[SlideSpan]:
        rows = self._db.execute(
            "SELECT slide_id, kind, start_s, end_s, thumbnail FROM spans WHERE recording_id = ? ORDER BY start_s, id",
            (recording_id,)).fetchall()
        return [SlideSpan(r[0], ScreenKind(r[1]), r[2], r[3], Path(r[4]) if r[4] else None) for r in rows]

    def save_spans(self, recording_id: int, spans: list[SlideSpan]) -> None:
        """Replace all of a recording's time spans at once, keeping the use counts right."""
        with self.transaction():
            self._give_back_uses(recording_id)
            self._db.execute("DELETE FROM spans WHERE recording_id = ?", (recording_id,))
            for span in spans:
                self.add_span(recording_id, span)

    def save_sentences(self, recording_id: int, linked: list[LinkedSentence]) -> None:
        with self.transaction():
            self._db.execute("DELETE FROM sentences WHERE recording_id = ?", (recording_id,))
            self._db.executemany(
                "INSERT INTO sentences (recording_id, start_s, end_s, text, unsure, speaker, slide_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(recording_id, ls.sentence.start_s, ls.sentence.end_s, ls.sentence.text, int(ls.sentence.unsure),
                  ls.sentence.speaker, ls.slide_id) for ls in linked])

    def sentences_for(self, recording_id: int) -> list[LinkedSentence]:
        rows = self._db.execute(
            "SELECT start_s, end_s, text, unsure, speaker, slide_id FROM sentences WHERE recording_id = ? "
            "ORDER BY start_s, id", (recording_id,)).fetchall()
        return [LinkedSentence(Sentence(r[0], r[1], r[2], bool(r[3]), r[4]), r[5]) for r in rows]

    def clear_recording_results(self, recording_id: int) -> None:
        """Undo everything processing this recording added, so it can be processed again."""
        with self.transaction():
            self._give_back_uses(recording_id)
            self._db.execute("DELETE FROM spans WHERE recording_id = ?", (recording_id,))
            self._db.execute("DELETE FROM sentences WHERE recording_id = ?", (recording_id,))
            # Slides first seen in this recording go too, unless another recording now uses them.
            self._db.execute(
                "DELETE FROM slides WHERE origin_source_id = ? "
                "AND id NOT IN (SELECT slide_id FROM spans WHERE slide_id IS NOT NULL) "
                "AND id NOT IN (SELECT slide_id FROM sentences WHERE slide_id IS NOT NULL)", (recording_id,))
        self._fingerprints = None

    def _give_back_uses(self, recording_id: int) -> None:
        """Take this recording off the use count of every slide it uses that another file first showed."""
        used = self._db.execute(
            "SELECT DISTINCT spans.slide_id FROM spans JOIN slides ON slides.id = spans.slide_id "
            "WHERE spans.recording_id = ? AND slides.origin_source_id != ?", (recording_id, recording_id)).fetchall()
        for (slide_id,) in used:
            self._db.execute("UPDATE slides SET use_count = use_count - 1 WHERE id = ?", (slide_id,))

    # --- steps ---------------------------------------------------------------------------------

    def mark_step_done(self, recording_id: int, step: str) -> None:
        self._db.execute("INSERT OR IGNORE INTO steps (recording_id, step) VALUES (?, ?)", (recording_id, step))

    def step_done(self, recording_id: int, step: str) -> bool:
        return self._db.execute("SELECT 1 FROM steps WHERE recording_id = ? AND step = ?",
                                (recording_id, step)).fetchone() is not None

    def clear_steps(self, recording_id: int) -> None:
        self._db.execute("DELETE FROM steps WHERE recording_id = ?", (recording_id,))
