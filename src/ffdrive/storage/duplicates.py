"""Exact duplicate files: the same content stored more than once, and which copy to keep (8.2).

Two files are duplicates only when their content is exactly the same (N1.3): the same bytes, by their SHA-256, or the
same content fingerprint (content.py), which leaves out only fields that change when a file is saved or downloaded,
such as dates and the program that saved it. Nothing is guessed.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime

from ffdrive.core.catalogue import Catalogue
from ffdrive.storage.content import METHODS
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import DuplicateGroup, FileRow, PlaceKind

# The copy kept is the one in the kind of place that comes first here.
KEEP_ORDER: tuple[PlaceKind, ...] = ("shared_site", "recording_platform", "folder", "personal_drive")


def find_duplicates(catalogue: Catalogue) -> list[DuplicateGroup]:
    """Groups of two or more active files with the same content, outside the app's place, the largest extra size first.

    Files are grouped by their content fingerprint; one with none (not made yet, or its content cannot be read) by the
    SHA-256 of its bytes. Files with the same bytes share one content, so they are always in one group. A group's
    copies are in keep order, so the first one is kept. Groups with the
    same extra size come by the kept copy's content id. Empty files, files that could not be read, and binned or
    removed files are never copies.
    """
    by_content: dict[tuple[str, str], list[FileRow]] = defaultdict(list)
    for row in Inventory(catalogue).files(("active",)):
        if row.content_id is not None:  # its content is not known, so it cannot be the same as another's
            by_content[_content_key(row)].append(row)
    groups = [_group(rows) for rows in by_content.values() if len(rows) > 1]
    return sorted(groups, key=lambda group: (-group.extra_bytes, group.content_id))


def _content_key(row: FileRow) -> tuple[str, str]:
    """What a file is grouped by: its content fingerprint and the method that made it; without one, the SHA-256 of its
    bytes."""
    if row.content_sha256 is not None:
        return row.content_method, row.content_sha256
    return METHODS["bytes"], row.sha256


def _group(rows: list[FileRow]) -> DuplicateGroup:
    copies = sorted(rows, key=_keep_rank)
    keep = copies[0]
    left_out = [dict(copy.left_out) for copy in copies]
    differs_in = sorted(name for name in {name for values in left_out for name in values}
                        if len({json.dumps(values.get(name)) for values in left_out}) > 1)
    return DuplicateGroup(content_id=keep.content_id, sha256=keep.sha256, size_bytes=keep.size_bytes, copies=copies,
                          keep=keep, extra_bytes=sum(copy.size_bytes for copy in copies[1:]),
                          match="same bytes" if len({copy.sha256 for copy in copies}) == 1 else "same content",
                          differs_in=differs_in)


def _keep_rank(row: FileRow) -> tuple[bool, int, bool, datetime | None, int, int]:
    """Puts the copy to keep first: an explicitly marked important file first (6.2), then by KEEP_ORDER, then the
    oldest change (an unknown date after every known one), then the shortest path, then the lowest file id."""
    return (not row.important, KEEP_ORDER.index(row.place_kind), row.modified_at is None, row.modified_at,
            len(str(row.path)), row.id)
