"""Folder-by-folder space breakdown for each scanned place.

Builds a nested folder tree from the catalogue's recorded files so the Storage page
can render an interactive sunburst map and sorted folder breakdown without touching disk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.storage.inventory import Inventory, UnknownPlaceError
from ffdrive.core.kinds import content_kind
from ffdrive.core.models import PRESENT_STATES, FileRow, PlaceKind

MAX_DIRECT_FILES = 40  # keep payloads compact when one folder holds thousands of tiny files


@dataclass(frozen=True)
class FileLeaf:
    name: str
    path: str
    bytes: int
    kind: str
    important: bool = False


@dataclass(frozen=True)
class FolderNode:
    name: str
    path: str
    bytes: int
    files: int
    by_kind: dict[str, int]
    folders: list[FolderNode]
    items: list[FileLeaf]
    smaller_files: int
    smaller_bytes: int
    important_files: int = 0  # of its files, those marked important, subfolders included


@dataclass(frozen=True)
class PlaceTree:
    name: str
    root: str
    kind: PlaceKind
    tree: FolderNode


class _Builder:
    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path
        self.bytes = 0
        self.files = 0
        self.by_kind: dict[str, int] = {}
        self.children: dict[str, _Builder] = {}
        self.direct_files: list[FileLeaf] = []
        self.important = 0

    def add(self, parts: tuple[str, ...], rel_path: str, size_bytes: int, kind: str, important: bool = False) -> None:
        self.bytes += size_bytes
        self.files += 1
        self.important += important
        self.by_kind[kind] = self.by_kind.get(kind, 0) + size_bytes
        if len(parts) == 1:
            self.direct_files.append(
                FileLeaf(name=parts[0], path=rel_path, bytes=size_bytes, kind=kind, important=important)
            )
            return
        head = parts[0]
        child_path = f"{self.path}/{head}" if self.path else head
        child = self.children.get(head)
        if child is None:
            child = _Builder(head, child_path)
            self.children[head] = child
        child.add(parts[1:], rel_path, size_bytes, kind, important)

    def freeze(self, max_files: int = MAX_DIRECT_FILES) -> FolderNode:
        folders = sorted(
            (child.freeze(max_files) for child in self.children.values()),
            key=lambda node: (-node.bytes, -node.files, node.name),
        )
        ordered = sorted(self.direct_files, key=lambda item: (-item.bytes, item.name))
        kept = ordered[:max_files]
        rest = ordered[max_files:]
        return FolderNode(
            name=self.name,
            path=self.path,
            bytes=self.bytes,
            files=self.files,
            by_kind=dict(sorted(self.by_kind.items(), key=lambda kv: (-kv[1], kv[0]))),
            folders=folders,
            items=kept,
            smaller_files=len(rest),
            smaller_bytes=sum(item.bytes for item in rest),
            important_files=self.important,
        )


def _target_under(root: Path, path: str) -> Path:
    if not path:
        return root
    raw = Path(path)
    if raw.is_absolute() or ".." in raw.parts:
        raise LookupError(f"path '{path}' lies outside the place's folder")
    return root / raw


def mark_important(catalogue: Catalogue, place: str, path: str, important: bool) -> tuple[int, int]:
    """Mark, or unmark, as important a file of a place, or every file in a folder of it and below (`path` relative to
    the place's folder, "" the whole place). Returns how many files are there and how many changed. Raises
    UnknownPlaceError for a place that does not exist, and LookupError when nothing is at `path`."""
    roots = Inventory(catalogue).place_roots()
    if place not in roots:
        raise UnknownPlaceError(f"no place called '{place}'")
    root = Path(roots[place])
    target = _target_under(root, path)
    there, changed = Inventory(catalogue).set_important_under(place, target, important)
    if not there:
        raise LookupError(f"no file in {place} at {path or 'its folder'}")
    return there, changed


def place_trees(catalogue: Catalogue, *, max_files: int = MAX_DIRECT_FILES) -> list[PlaceTree]:
    """Each scanned place's folder hierarchy, ordered by place name."""
    inventory = Inventory(catalogue)
    places = inventory.places()
    roots = inventory.place_roots()
    files = inventory.files(PRESENT_STATES)
    return build_place_trees(places, roots, files, max_files=max_files)


def folder_files(catalogue: Catalogue, place: str, path: str, limit: int, offset: int) -> tuple[list[FileLeaf], int]:
    """One page of the files directly in a folder of a place (`path` is relative to the place's folder, "" the place
    itself), the largest first; and how many there are in all. The tree holds only each folder's largest files: the
    rest come from here, a page at a time. Raises UnknownPlaceError for a place that does not exist."""
    inventory = Inventory(catalogue)
    roots = inventory.place_roots()
    if place not in roots:
        raise UnknownPlaceError(f"no place called '{place}'")
    root = Path(roots[place])
    target = _target_under(root, path)
    rows, total = inventory.files_in_folder(place, target, PRESENT_STATES, limit, offset)
    return [FileLeaf(name=row.path.name, path=row.path.relative_to(root).as_posix(), bytes=row.size_bytes,
                     kind=content_kind(row.path), important=row.important) for row in rows], total


def build_place_trees(
    places: list[tuple[str, PlaceKind]],
    roots: dict[str, str],
    files: list[FileRow],
    *,
    max_files: int = MAX_DIRECT_FILES,
) -> list[PlaceTree]:
    builders: dict[str, tuple[PlaceKind, Path, _Builder]] = {}
    for name, kind in places:
        raw_root = roots.get(name)
        if raw_root is None:
            continue
        builders[name] = (kind, Path(raw_root), _Builder(name, ""))

    for row in files:
        entry = builders.get(row.place_name)
        if entry is None:
            continue
        _, root_path, builder = entry
        try:
            rel = row.path.relative_to(root_path)
        except ValueError:
            rel = Path(row.path.name)
        if not rel.parts:
            continue
        builder.add(rel.parts, rel.as_posix(), row.size_bytes, content_kind(row.path), row.important)

    return [
        PlaceTree(name=name, root=str(root_path), kind=kind, tree=builder.freeze(max_files))
        for name, (kind, root_path, builder) in builders.items()
    ]
