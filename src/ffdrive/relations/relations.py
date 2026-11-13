from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from ffdrive.db import relations as db
from ffdrive.db.catalogue import Catalogue
from ffdrive.storage.duplicates import find_duplicates

UNDIRECTED = ("same_content", "shares_slides", "same_topic")
DIRECTED = ("version_of", "mentions")
KINDS = UNDIRECTED + DIRECTED


class RelationRefused(ValueError):
    pass


@dataclass(frozen=True)
class Relation:
    from_file: int
    to_file: int
    kind: str
    strength: float
    evidence: str

    def stored(self) -> Relation:
        if self.kind in UNDIRECTED and self.from_file > self.to_file:
            return replace(self, from_file=self.to_file, to_file=self.from_file)
        return self


@dataclass(frozen=True)
class RunReport:
    source: str
    files_checked: int | None
    added: int
    updated: int
    removed: int


def due_files(catalogue: Catalogue) -> list[int]:
    return db.due_files(catalogue)


def write_relations(catalogue: Catalogue, source: str, relations: Iterable[Relation], now: datetime,
                    checked: set[int] | None = None, settles_due: bool = True) -> RunReport:
    wanted = _checked(source, [relation.stored() for relation in relations], checked)
    with catalogue.transaction():
        existing = {(row[1], row[2], row[3]): row for row in db.source_relations(catalogue, source, checked)}
        added = updated = 0
        for key, relation in wanted.items():
            before = existing.get(key)
            if before is None:
                db.add_relation(catalogue, *key, relation.strength, relation.evidence, source, now)
                added += 1
                continue
            if abs(before[4] - relation.strength) > 1e-6 or before[5] != relation.evidence:
                updated += 1
            db.renew_relation(catalogue, before[0], relation.strength, relation.evidence, now)
        gone = [row[0] for key, row in existing.items() if key not in wanted]
        db.drop_relations(catalogue, gone)
        if settles_due:
            db.settle_due(catalogue, checked)
        checked_count = None if checked is None else len(checked)
        db.add_run(catalogue, source, now, checked_count, added, updated, len(gone))
    return RunReport(source, checked_count, added, updated, len(gone))


def remove_source(catalogue: Catalogue, source: str) -> int:
    return db.drop_source(catalogue, source)


def run_relations(catalogue: Catalogue, now: datetime) -> RunReport:
    due = due_files(catalogue)
    if not due:
        return RunReport("ffdrive", 0, 0, 0, 0)
    found: dict[tuple[int, int, str], Relation] = {}

    for group in find_duplicates(catalogue):
        keep_id = group.keep.id
        reason = "identical file bytes" if group.match == "same bytes" else "identical content"
        for copy in group.copies:
            if copy.id != keep_id:
                rel = Relation(keep_id, copy.id, "same_content", 1.0, reason).stored()
                found[(rel.from_file, rel.to_file, rel.kind)] = rel

    for newer_id, older_id, newer_rev, older_rev in db.version_file_pairs(catalogue):
        label = (f"rev {newer_rev} updates rev {older_rev}" if newer_rev and older_rev
                 else f"rev {newer_rev} updates earlier version" if newer_rev
                 else "newer version")
        rel = Relation(newer_id, older_id, "version_of", 0.9, label)
        found[(rel.from_file, rel.to_file, rel.kind)] = rel

    for a_id, b_id, shared, min_total in db.shared_slide_file_pairs(catalogue):
        strength = min(0.95, max(0.25, round(shared / min_total, 2)))
        noun = "slide" if shared == 1 else "slides"
        rel = Relation(a_id, b_id, "shares_slides", strength, f"{shared} shared {noun}").stored()
        found[(rel.from_file, rel.to_file, rel.kind)] = rel

    candidates = db.mention_candidates(catalogue)
    for from_id, _, _, text in candidates:
        if not text:
            continue
        haystack = text.lower()
        for to_id, name, doc_number, _ in candidates:
            if from_id == to_id:
                continue
            stem = Path(name).stem
            if doc_number and len(doc_number) >= 4 and doc_number.lower() in haystack:
                rel = Relation(from_id, to_id, "mentions", 0.75, f"mentions document {doc_number}")
                found[(rel.from_file, rel.to_file, rel.kind)] = rel
            elif len(stem) >= 6 and stem.lower() in haystack:
                rel = Relation(from_id, to_id, "mentions", 0.55, f"mentions {name}")
                found[(rel.from_file, rel.to_file, rel.kind)] = rel

    return write_relations(catalogue, "ffdrive", found.values(), now)


def _checked(source: str, relations: list[Relation], checked: set[int] | None) -> dict[tuple[int, int, str], Relation]:
    if not source.strip():
        raise RelationRefused("a relation needs a source: the name and version of what worked it out")
    wanted: dict[tuple[int, int, str], Relation] = {}
    for relation in relations:
        if relation.kind not in KINDS:
            raise RelationRefused(f"there is no relation called {relation.kind}; it is one of {', '.join(KINDS)}")
        if relation.from_file == relation.to_file:
            raise RelationRefused(f"a file cannot be related to itself: {relation.from_file}")
        if not 0 < relation.strength <= 1:
            raise RelationRefused(f"a relation's strength is more than 0 and at most 1, not {relation.strength}")
        if not relation.evidence.strip():
            raise RelationRefused("a relation needs its evidence: why the two files relate")
        if checked is not None and relation.from_file not in checked and relation.to_file not in checked:
            raise RelationRefused(
                f"the relation {relation.from_file}–{relation.to_file} touches no file that was checked")
        key = (relation.from_file, relation.to_file, relation.kind)
        if key in wanted:
            raise RelationRefused(
                f"the relation {relation.from_file}–{relation.to_file} ({relation.kind}) is given twice")
        wanted[key] = relation
    return wanted
