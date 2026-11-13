"""Links between scanned files: copies, versions, shared slides, mentions and verified sub-clips."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.readable import clock
from ffdrive.processing.subclips import MIN_MATCHED_SHARE
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.near_duplicates import find_near_duplicates

KINDS = ("same_content", "version_of", "shares_slides", "mentions", "part_of")
DIRECTED = ("version_of", "mentions", "part_of")
SOURCE = "ffdrive"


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

    for group in find_duplicates(catalogue):
        keep_id = group.keep.id
        evidence = "identical file bytes" if group.match == "same bytes" else "identical content"
        for copy in group.copies:
            if copy.id != keep_id:
                _keep(found, Relation(keep_id, copy.id, "same_content", 1.0, evidence))

    for newer_id, older_id, newer_rev, older_rev in _version_file_pairs(catalogue):
        evidence = (
            f"rev {newer_rev} updates rev {older_rev}"
            if newer_rev and older_rev
            else f"rev {newer_rev} updates an earlier version"
            if newer_rev
            else "newer version"
        )
        _keep(found, Relation(newer_id, older_id, "version_of", 0.9, evidence))

    for a_id, b_id, shared, min_total in _shared_slide_file_pairs(catalogue):
        strength = min(0.95, max(0.25, round(shared / min_total, 2)))
        noun = "slide" if shared == 1 else "slides"
        _keep(found, Relation(a_id, b_id, "shares_slides", strength, f"{shared} shared {noun}"))

    candidates = _mention_candidates(catalogue)
    for from_id, _, _, text in candidates:
        if not text:
            continue
        haystack = text.lower()
        for to_id, name, doc_number, _ in candidates:
            if from_id == to_id:
                continue
            stem = Path(name).stem
            if doc_number and len(doc_number) >= 4 and doc_number.lower() in haystack:
                _keep(found, Relation(from_id, to_id, "mentions", 0.75, f"mentions document {doc_number}"))
            elif len(stem) >= 6 and stem.lower() in haystack:
                _keep(found, Relation(from_id, to_id, "mentions", 0.55, f"mentions {name}"))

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


def run_relations(catalogue: Catalogue, now: datetime) -> RelationsReport:
    """Replace the `SOURCE` rows in `relations` with `find_relations(catalogue)` in one transaction."""
    wanted = {(rel.from_file, rel.to_file, rel.kind): rel for rel in find_relations(catalogue)}
    with catalogue.transaction():
        existing = {
            (int(row[1]), int(row[2]), str(row[3])): row
            for row in catalogue.connection.execute(
                "SELECT id, from_file, to_file, kind, strength, evidence FROM relations WHERE source = %s",
                (SOURCE,),
            ).fetchall()
        }
        added = updated = 0
        for key, relation in wanted.items():
            before = existing.get(key)
            if before is None:
                catalogue.connection.execute(
                    "INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (*key, relation.strength, relation.evidence, SOURCE, now),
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


def _version_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, str | None, str | None]]:
    return catalogue.connection.execute(
        "SELECT fn.id, fo.id, fn.revision, fo.revision "
        "FROM content_versions cv "
        "JOIN files fn ON fn.content_id = cv.newer_id AND fn.state = 'active' "
        "JOIN places pn ON pn.id = fn.place_id AND pn.kind <> 'app' "
        "JOIN files fo ON fo.content_id = cv.older_id AND fo.state = 'active' "
        "JOIN places po ON po.id = fo.place_id AND po.kind <> 'app' "
        "WHERE fn.id <> fo.id "
        "ORDER BY fn.id, fo.id"
    ).fetchall()


def _shared_slide_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, int, int]]:
    return catalogue.connection.execute(
        "WITH content_slides AS ("
        "  SELECT DISTINCT origin_content_id AS content_id, id AS slide_id FROM slides WHERE origin_content_id IS NOT NULL "
        "  UNION "
        "  SELECT DISTINCT content_id, slide_id FROM spans WHERE slide_id IS NOT NULL"
        "), counts AS ("
        "  SELECT content_id, count(*) AS total FROM content_slides GROUP BY content_id"
        ") "
        "SELECT LEAST(fa.id, fb.id), GREATEST(fa.id, fb.id), count(DISTINCT a.slide_id)::int, "
        "  GREATEST(LEAST(ca.total, cb.total), 1)::int "
        "FROM content_slides a "
        "JOIN content_slides b ON b.slide_id = a.slide_id AND a.content_id < b.content_id "
        "JOIN counts ca ON ca.content_id = a.content_id "
        "JOIN counts cb ON cb.content_id = b.content_id "
        "JOIN files fa ON fa.content_id = a.content_id AND fa.state = 'active' "
        "JOIN places pa ON pa.id = fa.place_id AND pa.kind <> 'app' "
        "JOIN files fb ON fb.content_id = b.content_id AND fb.state = 'active' "
        "JOIN places pb ON pb.id = fb.place_id AND pb.kind <> 'app' "
        "WHERE fa.id <> fb.id "
        "GROUP BY LEAST(fa.id, fb.id), GREATEST(fa.id, fb.id), ca.total, cb.total "
        "ORDER BY 1, 2"
    ).fetchall()


def _mention_candidates(catalogue: Catalogue) -> list[tuple[int, str, str | None, str]]:
    return catalogue.connection.execute(
        "SELECT f.id, regexp_replace(f.path, '^.*/', ''), f.doc_number, "
        "  coalesce((SELECT string_agg(p.resolved_text, ' ' ORDER BY p.ordinal) "
        "            FROM pieces p WHERE p.content_id = f.content_id), '') "
        "FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE pl.kind <> 'app' AND f.state = 'active' "
        "ORDER BY f.id"
    ).fetchall()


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
