"""Two-step relation map and permission-filtered file lookup for Search's Map tab."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.kinds import content_kind
from ffdrive.storage.relations import DIRECTED

FIRST_RING = 8
SECOND_RING = 4

_VISIBLE = ("p.kind <> 'app' AND f.state IN ('active', 'compressed') "
            "AND p.acl_principals && %(allowed)s::text[]")


class NotVisible(LookupError):
    """The file does not exist or is in a place the viewer may not open."""


@dataclass(frozen=True)
class MapNode:
    file_id: int
    name: str
    place: str
    path: str
    kind: str
    size_bytes: int
    modified_at: datetime | None
    depth: int | None
    via: int | None
    more: int


@dataclass(frozen=True)
class MapEdge:
    from_file: int
    to_file: int
    kind: str
    strength: float
    evidence: str
    directed: bool


@dataclass(frozen=True)
class RelationMap:
    focus: int
    nodes: list[MapNode]
    edges: list[MapEdge]


@dataclass(frozen=True)
class FileHit:
    file_id: int
    name: str
    place: str
    path: str
    kind: str
    size_bytes: int
    modified_at: datetime | None
    matched_in: str
    snippet: str | None


def neighbourhood(
    catalogue: Catalogue,
    focus: int,
    principals: frozenset[str],
    keep: list[int] | None = None,
) -> RelationMap:
    allowed = _allowed(principals)
    files = _visible_files(catalogue, allowed)
    if focus not in files:
        raise NotVisible("no such file you may open")
    visible = set(files)
    placed: dict[int, tuple[int | None, int | None]] = {focus: (0, None)}
    first = _strongest(_links(catalogue, {focus}, visible).get(focus, []), placed, FIRST_RING)
    for other in first:
        placed[other] = (1, focus)
    near = _links(catalogue, set(first), visible)
    for parent in first:
        for other in _strongest(near.get(parent, []), placed, SECOND_RING):
            placed[other] = (2, parent)
    for trail in keep or []:
        if trail in visible and trail not in placed:
            placed[trail] = (None, None)
    links = _links(catalogue, set(placed), visible)
    edges = [
        MapEdge(int(from_file), int(to_file), str(kind), float(strength), str(evidence), directed=kind in DIRECTED)
        for from_file, to_file, kind, strength, evidence in _relations_among(catalogue, set(placed))
    ]
    nodes = [
        _node(files[file_id], file_id, depth, via, _more(file_id, links, placed))
        for file_id, (depth, via) in placed.items()
    ]
    return RelationMap(focus, nodes, edges)


def find_files(
    catalogue: Catalogue,
    query: str,
    principals: frozenset[str],
    limit: int = 50,
) -> list[FileHit]:
    allowed = _allowed(principals)
    cleaned = query.strip()
    if not cleaned:
        rows = _search_rows(catalogue, None, allowed, limit)
    else:
        if not any(ch.isalnum() for ch in cleaned):
            return []
        escaped = cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = _search_rows(catalogue, f"%{escaped}%", allowed, limit)
    hits: list[FileHit] = []
    for file_id, path, place, root, size_bytes, modified_at, name_match, title_match, text in rows:
        matched_in = "name" if name_match else "title" if title_match else "text"
        snippet = _snippet(text, cleaned) if text and cleaned else None
        hits.append(
            FileHit(
                int(file_id),
                Path(path).name,
                str(place),
                Path(path).relative_to(root).as_posix(),
                content_kind(Path(path)),
                int(size_bytes),
                modified_at,
                matched_in,
                snippet,
            )
        )
    return hits


def _allowed(principals: Iterable[str]) -> list[str]:
    return sorted({name for name in principals if name} | {"*"})


def may_view(catalogue: Catalogue, file_id: int, principals: Iterable[str]) -> bool:
    """Whether someone with these principals may view this file of a scanned place, as the map decides."""
    return catalogue.connection.execute(
        f"SELECT 1 FROM files f JOIN places p ON p.id = f.place_id WHERE f.id = %(id)s AND {_VISIBLE}",
        {"id": file_id, "allowed": _allowed(principals)}).fetchone() is not None


def visible_files(catalogue: Catalogue, principals: Iterable[str]) -> dict[int, tuple]:
    """Every file someone with these principals may view, by id: (path, place, its root, size, modified)."""
    return _visible_files(catalogue, _allowed(principals))


def relations_touching(catalogue: Catalogue, ids: set[int]) -> list[tuple[int, int, str, float, str]]:
    """Every relation of these files: (from, to, kind, strength, evidence), the strongest first."""
    if not ids:
        return []
    return catalogue.connection.execute(
        "SELECT from_file, to_file, kind, strength, evidence FROM relations "
        "WHERE from_file = ANY(%s) OR to_file = ANY(%s) ORDER BY strength DESC, id",
        (list(ids), list(ids))).fetchall()


def relations_among(catalogue: Catalogue, ids: set[int]) -> list[tuple]:
    """The relations between these files only: (from, to, kind, strength, evidence, source), the strongest first."""
    if not ids:
        return []
    return catalogue.connection.execute(
        "SELECT from_file, to_file, kind, strength, evidence, source FROM relations "
        "WHERE from_file = ANY(%s) AND to_file = ANY(%s) ORDER BY strength DESC, id",
        (list(ids), list(ids))).fetchall()


def _visible_files(catalogue: Catalogue, allowed: list[str]) -> dict[int, tuple]:
    rows = catalogue.connection.execute(
        "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at "
        f"FROM files f JOIN places p ON p.id = f.place_id WHERE {_VISIBLE}",
        {"allowed": allowed},
    ).fetchall()
    return {int(row[0]): row[1:] for row in rows}


def _links_of(catalogue: Catalogue, ids: set[int]) -> list[tuple[int, int, float]]:
    if not ids:
        return []
    items = list(ids)
    return catalogue.connection.execute(
        "SELECT from_file, to_file, strength FROM relations WHERE from_file = ANY(%s) OR to_file = ANY(%s)",
        (items, items),
    ).fetchall()


def _relations_among(catalogue: Catalogue, ids: set[int]) -> list[tuple]:
    if not ids:
        return []
    items = list(ids)
    return catalogue.connection.execute(
        "SELECT from_file, to_file, kind, strength, evidence FROM relations "
        "WHERE from_file = ANY(%s) AND to_file = ANY(%s) ORDER BY strength DESC, id",
        (items, items),
    ).fetchall()


def _search_rows(catalogue: Catalogue, pattern: str | None, allowed: list[str], limit: int) -> list[tuple]:
    if pattern is None:
        return catalogue.connection.execute(
            "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at, TRUE, FALSE, NULL::text "
            f"FROM files f JOIN places p ON p.id = f.place_id WHERE {_VISIBLE} "
            "ORDER BY p.name, f.path LIMIT %(limit)s",
            {"allowed": allowed, "limit": limit},
        ).fetchall()
    return catalogue.connection.execute(
        "SELECT f.id, f.path, p.name, p.root, f.size_bytes, f.modified_at, "
        "  regexp_replace(f.path, '^.*/', '') ILIKE %(p)s, coalesce(f.title, '') ILIKE %(p)s, hit.text "
        "FROM files f JOIN places p ON p.id = f.place_id "
        "LEFT JOIN LATERAL ("
        "  SELECT t.text FROM ("
        "    SELECT s.text FROM slides s WHERE s.origin_content_id = f.content_id "
        "    UNION ALL "
        "    SELECT n.text FROM sentences n WHERE n.content_id = f.content_id"
        "  ) t WHERE t.text ILIKE %(p)s LIMIT 1"
        ") hit ON TRUE "
        f"WHERE {_VISIBLE} "
        "  AND (regexp_replace(f.path, '^.*/', '') ILIKE %(p)s OR coalesce(f.title, '') ILIKE %(p)s "
        "       OR hit.text IS NOT NULL) "
        "ORDER BY 7 DESC, 8 DESC, f.path LIMIT %(limit)s",
        {"p": pattern, "allowed": allowed, "limit": limit},
    ).fetchall()


def _snippet(text: str, needle: str) -> str:
    flat = " ".join(text.split())
    pos = flat.lower().find(needle.lower())
    if pos < 0 or len(flat) <= 160:
        return flat[:160]
    start = max(0, pos - 60)
    end = min(len(flat), pos + len(needle) + 80)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    return f"{prefix}{flat[start:end]}{suffix}"


def _links(catalogue: Catalogue, ids: set[int], visible: set[int]) -> dict[int, list[tuple[float, int]]]:
    best: dict[tuple[int, int], float] = {}
    for one, other, strength in _links_of(catalogue, ids):
        one_id, other_id = int(one), int(other)
        if one_id in visible and other_id in visible:
            for pair in ((one_id, other_id), (other_id, one_id)):
                if pair[0] in ids:
                    best[pair] = max(best.get(pair, 0.0), float(strength))
    links: dict[int, list[tuple[float, int]]] = {}
    for (one_id, other_id), strength in best.items():
        links.setdefault(one_id, []).append((strength, other_id))
    return links


def _strongest(neighbours: list[tuple[float, int]], placed: dict, limit: int) -> list[int]:
    fresh = sorted((-strength, other) for strength, other in neighbours if other not in placed)
    return [other for _, other in fresh[:limit]]


def _more(file_id: int, links: dict, placed: dict) -> int:
    return sum(1 for _, other in links.get(file_id, []) if other not in placed)


def _node(row: tuple, file_id: int, depth: int | None, via: int | None, more: int) -> MapNode:
    path, place, root, size_bytes, modified_at = row
    return MapNode(
        file_id,
        Path(path).name,
        str(place),
        Path(path).relative_to(root).as_posix(),
        content_kind(Path(path)),
        int(size_bytes),
        modified_at,
        depth,
        via,
        more,
    )
