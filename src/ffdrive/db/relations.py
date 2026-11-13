from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from ffdrive.db.catalogue import Catalogue
from ffdrive.db.outbox import queue_contents

VISIBLE = ("p.kind <> 'app' AND EXISTS (SELECT 1 FROM unnest(p.acl_principals) who "
           "WHERE who = '*' OR lower(who) = ANY(%(lowers)s))")
PRESENT = "f.state IN ('active', 'empty', 'unreadable')"


def _lowers(principals: Iterable[str]) -> list[str]:
    return sorted({name.strip().lower() for name in principals if name and name.strip()})


def resolve_principals(catalogue: Catalogue, names: Iterable[str]) -> frozenset[str]:
    lowers = _lowers(names)
    base = {"*", *(name.strip() for name in names if name and name.strip())}
    if not lowers:
        return frozenset(base)
    matched = {row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT who FROM places, unnest(acl_principals) who WHERE lower(who) = ANY(%s)", (lowers,))}
    return frozenset(base | matched)


def source_relations(catalogue: Catalogue, source: str, touching: set[int] | None) -> list[tuple]:
    ids = None if touching is None else list(touching)
    return catalogue.connection.execute(
        "SELECT id, from_file, to_file, kind, strength, evidence FROM relations WHERE source = %s "
        "AND (%s::bigint[] IS NULL OR from_file = ANY(%s) OR to_file = ANY(%s))", (source, ids, ids, ids)).fetchall()


def add_relation(catalogue: Catalogue, from_file: int, to_file: int, kind: str, strength: float, evidence: str,
                 source: str, now: datetime) -> None:
    catalogue.connection.execute(
        "INSERT INTO relations (from_file, to_file, kind, strength, evidence, source, computed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)", (from_file, to_file, kind, strength, evidence, source, now))


def renew_relation(catalogue: Catalogue, relation_id: int, strength: float, evidence: str, now: datetime) -> None:
    catalogue.connection.execute("UPDATE relations SET strength = %s, evidence = %s, computed_at = %s WHERE id = %s",
                                 (strength, evidence, now, relation_id))


def drop_relations(catalogue: Catalogue, relation_ids: list[int]) -> None:
    if relation_ids:
        catalogue.connection.execute("DELETE FROM relations WHERE id = ANY(%s)", (relation_ids,))


def drop_source(catalogue: Catalogue, source: str) -> int:
    return catalogue.connection.execute("DELETE FROM relations WHERE source = %s", (source,)).rowcount


def settle_due(catalogue: Catalogue, checked: set[int] | None) -> None:
    ids = None if checked is None else list(checked)
    catalogue.connection.execute("UPDATE files SET relations_due = FALSE WHERE %s::bigint[] IS NULL OR id = ANY(%s)",
                                 (ids, ids))


def add_run(catalogue: Catalogue, source: str, started_at: datetime, files_checked: int | None, added: int,
            updated: int, removed: int) -> None:
    catalogue.connection.execute(
        "INSERT INTO relation_runs (source, started_at, finished_at, files_checked, added, updated, removed) "
        "VALUES (%s, %s, now(), %s, %s, %s, %s)", (source, started_at, files_checked, added, updated, removed))


def due_files(catalogue: Catalogue) -> list[int]:
    return [row[0] for row in catalogue.connection.execute(
        f"SELECT f.id FROM files f JOIN places p ON p.id = f.place_id WHERE p.kind <> 'app' AND f.relations_due "
        f"AND {PRESENT} ORDER BY f.id")]


def visible_places(catalogue: Catalogue, principals: Iterable[str]) -> set[int]:
    return {row[0] for row in catalogue.connection.execute(
        f"SELECT p.id FROM places p WHERE {VISIBLE}", {"lowers": _lowers(principals)})}


def place_access(catalogue: Catalogue) -> list[tuple[str, list[str]]]:
    return [(name, list(who)) for name, who in catalogue.connection.execute(
        "SELECT name, acl_principals FROM places WHERE kind <> 'app' ORDER BY name")]


def set_place_viewers(catalogue: Catalogue, name: str, viewers: list[str]) -> bool:
    with catalogue.connection.transaction():
        row = catalogue.connection.execute(
            "UPDATE places SET acl_principals = %s WHERE name = %s AND kind <> 'app' RETURNING id",
            (viewers, name)).fetchone()
        if row is None:
            return False
        place_id = row[0]
        affected = {r[0] for r in catalogue.connection.execute(
            "SELECT content_id FROM files WHERE place_id = %s AND content_id IS NOT NULL "
            "UNION SELECT id FROM contents WHERE %s = ANY(last_place_ids)", (place_id, place_id))}
        queue_contents(catalogue, affected)
    return True


def search_rows(catalogue: Catalogue, pattern: str | None, principals: Iterable[str], limit: int) -> list[tuple]:
    lowers = _lowers(principals)
    if pattern is None:
        return catalogue.connection.execute(
            "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at, TRUE, FALSE, NULL::text "
            f"FROM files f JOIN places p ON p.id = f.place_id WHERE {VISIBLE} AND {PRESENT} "
            "ORDER BY p.name, f.path LIMIT %(limit)s",
            {"lowers": lowers, "limit": limit}).fetchall()
    return catalogue.connection.execute(
        "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at, "
        "  regexp_replace(f.path, '^.*/', '') ILIKE %(p)s, coalesce(f.title, '') ILIKE %(p)s, hit.text "
        "FROM files f JOIN places p ON p.id = f.place_id "
        "LEFT JOIN LATERAL (SELECT t.text FROM (SELECT s.text FROM slides s WHERE s.origin_content_id = f.content_id "
        "  UNION ALL SELECT n.text FROM sentences n WHERE n.content_id = f.content_id) t "
        "  WHERE t.text ILIKE %(p)s LIMIT 1) hit ON TRUE "
        f"WHERE {VISIBLE} AND {PRESENT} "
        "  AND (regexp_replace(f.path, '^.*/', '') ILIKE %(p)s OR coalesce(f.title, '') ILIKE %(p)s "
        "       OR hit.text IS NOT NULL) "
        "ORDER BY 7 DESC, 8 DESC, f.path LIMIT %(limit)s",
        {"p": pattern, "lowers": lowers, "limit": limit}).fetchall()


def visible_files(catalogue: Catalogue, principals: Iterable[str]) -> dict[int, tuple]:
    rows = catalogue.connection.execute(
        "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at FROM files f JOIN places p ON p.id = f.place_id "
        f"WHERE {VISIBLE} AND {PRESENT}", {"lowers": _lowers(principals)}).fetchall()
    return {row[0]: row[1:] for row in rows}


def first_visible_files(catalogue: Catalogue, content_ids: set[int], principals: Iterable[str]) -> dict[int, int]:
    if not content_ids:
        return {}
    rows = catalogue.connection.execute(
        "SELECT DISTINCT ON (f.content_id) f.content_id, f.id "
        "FROM files f JOIN places p ON p.id = f.place_id "
        f"WHERE {VISIBLE} AND f.state = 'active' AND f.content_id = ANY(%(cids)s) "
        "ORDER BY f.content_id, p.name, f.path",
        {"lowers": _lowers(principals), "cids": sorted(content_ids)}).fetchall()
    return dict(rows)


def links_of(catalogue: Catalogue, ids: set[int]) -> list[tuple[int, int, float]]:
    if not ids:
        return []
    return catalogue.connection.execute(
        "SELECT from_file, to_file, strength FROM relations WHERE from_file = ANY(%s) OR to_file = ANY(%s)",
        (list(ids), list(ids))).fetchall()


def relations_among(catalogue: Catalogue, ids: set[int]) -> list[tuple]:
    if not ids:
        return []
    return catalogue.connection.execute(
        "SELECT from_file, to_file, kind, strength, evidence, source FROM relations "
        "WHERE from_file = ANY(%s) AND to_file = ANY(%s) ORDER BY strength DESC, id",
        (list(ids), list(ids))).fetchall()


def version_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, str | None, str | None]]:
    return catalogue.connection.execute(
        "SELECT fn.id, fo.id, fn.revision, fo.revision "
        "FROM content_versions cv "
        "JOIN files fn ON fn.content_id = cv.newer_id AND fn.state = 'active' "
        "JOIN places pn ON pn.id = fn.place_id AND pn.kind <> 'app' "
        "JOIN files fo ON fo.content_id = cv.older_id AND fo.state = 'active' "
        "JOIN places po ON po.id = fo.place_id AND po.kind <> 'app' "
        "WHERE fn.id <> fo.id").fetchall()


def shared_slide_file_pairs(catalogue: Catalogue) -> list[tuple[int, int, int, int]]:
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
        "GROUP BY LEAST(fa.id, fb.id), GREATEST(fa.id, fb.id), ca.total, cb.total").fetchall()


def mention_candidates(catalogue: Catalogue) -> list[tuple[int, str, str | None, str]]:
    return catalogue.connection.execute(
        "SELECT f.id, regexp_replace(f.path, '^.*/', ''), f.doc_number, "
        "  coalesce((SELECT string_agg(p.resolved_text, ' ') FROM pieces p WHERE p.content_id = f.content_id), '') "
        "FROM files f JOIN places pl ON pl.id = f.place_id "
        "WHERE pl.kind <> 'app' AND f.state = 'active'").fetchall()
