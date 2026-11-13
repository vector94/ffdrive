from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ffdrive.core.kinds import content_kind
from ffdrive.db import relations as db
from ffdrive.db.catalogue import Catalogue
from ffdrive.relations.relations import DIRECTED

FIRST_RING = 8
SECOND_RING = 4


class NotVisible(LookupError):
    pass


@dataclass(frozen=True)
class Node:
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
class Edge:
    from_file: int
    to_file: int
    kind: str
    strength: float
    evidence: str
    source: str
    directed: bool


@dataclass(frozen=True)
class Graph:
    focus: int
    nodes: list[Node]
    edges: list[Edge]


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


def neighbourhood(catalogue: Catalogue, focus: int, who: str | Iterable[str], keep: list[int] | None = None) -> Graph:
    principals = [who] if isinstance(who, str) else list(who)
    files = db.visible_files(catalogue, principals)
    if focus not in files:
        raise NotVisible(f"no file {focus} you may view")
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
    edges = [Edge(*row, directed=row[2] in DIRECTED) for row in db.relations_among(catalogue, set(placed))]
    nodes = [_node(files[file_id], file_id, depth, via, _more(file_id, links, placed))
             for file_id, (depth, via) in placed.items()]
    return Graph(focus, nodes, edges)


def search_files(catalogue: Catalogue, query: str, who: str | Iterable[str], limit: int = 50) -> list[FileHit]:
    principals = [who] if isinstance(who, str) else list(who)
    cleaned = query.strip()
    if not cleaned:
        rows = db.search_rows(catalogue, None, principals, limit)
    else:
        escaped = cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if not any(ch.isalnum() for ch in cleaned):
            return []
        rows = db.search_rows(catalogue, f"%{escaped}%", principals, limit)
    hits: list[FileHit] = []
    for file_id, path, place, root, size_bytes, modified_at, name_match, title_match, text in rows:
        matched_in = "name" if name_match else "title" if title_match else "text"
        snippet = _snippet(text, cleaned) if text and cleaned else None
        hits.append(FileHit(file_id, Path(path).name, place, Path(path).relative_to(root).as_posix(),
                            content_kind(Path(path)), size_bytes, modified_at, matched_in, snippet))
    return hits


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
    for one, other, strength in db.links_of(catalogue, ids):
        if one in visible and other in visible:
            for pair in ((one, other), (other, one)):
                if pair[0] in ids:
                    best[pair] = max(best.get(pair, 0.0), strength)
    links: dict[int, list[tuple[float, int]]] = {}
    for (one, other), strength in best.items():
        links.setdefault(one, []).append((strength, other))
    return links


def _strongest(neighbours: list[tuple[float, int]], placed: dict, limit: int) -> list[int]:
    fresh = sorted((-strength, other) for strength, other in neighbours if other not in placed)
    return [other for _, other in fresh[:limit]]


def _more(file_id: int, links: dict, placed: dict) -> int:
    return sum(1 for _, other in links.get(file_id, []) if other not in placed)


def _node(row: tuple, file_id: int, depth: int | None, via: int | None, more: int) -> Node:
    path, place, root, size_bytes, modified_at = row
    return Node(file_id, Path(path).name, place, Path(path).relative_to(root).as_posix(), content_kind(Path(path)),
                size_bytes, modified_at, depth, via, more)
