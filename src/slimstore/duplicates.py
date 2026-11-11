"""Exact duplicate files: the same content stored more than once, and which copy to keep (8.2).

Two files are duplicates only when their content is exactly the same, by its SHA-256 (N1.3). Nothing is guessed.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from slimstore.catalogue import Catalogue
from slimstore.inventory import Inventory
from slimstore.models import DuplicateGroup, FileRow, PlaceKind

# The copy kept is the one in the kind of place that comes first here.
KEEP_ORDER: tuple[PlaceKind, ...] = ("shared_site", "recording_platform", "folder", "personal_drive")


def find_duplicates(catalogue: Catalogue) -> list[DuplicateGroup]:
    """Groups of two or more active files with the same content, outside the app's place, the largest extra size first.

    A group's copies are in keep order, so the first one is kept. Groups with the same extra size come by content id.
    Empty files, files that could not be read, and binned or removed files are never copies.
    """
    by_content: dict[int, list[FileRow]] = defaultdict(list)
    for row in Inventory(catalogue).files(("active",)):
        if row.content_id is not None:  # its content is not known, so it cannot be the same as another's
            by_content[row.content_id].append(row)
    groups = [_group(content_id, rows) for content_id, rows in by_content.items() if len(rows) > 1]
    return sorted(groups, key=lambda group: (-group.extra_bytes, group.content_id))


def _group(content_id: int, rows: list[FileRow]) -> DuplicateGroup:
    copies = sorted(rows, key=_keep_rank)
    keep = copies[0]
    return DuplicateGroup(content_id=content_id, sha256=keep.sha256, size_bytes=keep.size_bytes, copies=copies,
                          keep=keep, extra_bytes=keep.size_bytes * (len(copies) - 1))


def _keep_rank(row: FileRow) -> tuple[int, bool, datetime | None, int, int]:
    """Puts the copy to keep first: by KEEP_ORDER, then the oldest change (an unknown date after every known one),
    then the shortest path, then the lowest file id."""
    return (KEEP_ORDER.index(row.place_kind), row.modified_at is None, row.modified_at, len(str(row.path)), row.id)
