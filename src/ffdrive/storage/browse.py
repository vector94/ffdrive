"""Browsing local folders and checking typed paths for the admin's folder picker."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ffdrive.core.kinds import kind_of


class BrowseRefused(ValueError):
    pass


@dataclass(frozen=True)
class BrowseEntry:
    name: str
    path: Path
    kind: Literal["folder", "file"]
    size_bytes: int | None = None


@dataclass(frozen=True)
class BrowseListing:
    path: Path
    parent: Path | None
    selected_file: Path | None
    entries: list[BrowseEntry]


@dataclass(frozen=True)
class InspectedPath:
    exists: bool
    kind: Literal["folder", "file"] | None
    resolved: Path | None
    processable: bool


def browse_path(raw: str = "") -> BrowseListing:
    text = raw.strip()
    try:
        target = Path(text).expanduser() if text else Path.home()
    except (RuntimeError, ValueError):
        raise BrowseRefused(f"no such file or folder: {text}") from None
    if not target.exists():
        raise BrowseRefused(f"no such file or folder: {text}")
    resolved = target.resolve()
    if resolved.is_file():
        folder, selected = resolved.parent, resolved
    elif resolved.is_dir():
        folder, selected = resolved, None
    else:
        raise BrowseRefused(f"no such file or folder: {text}")
    folders: list[BrowseEntry] = []
    files: list[BrowseEntry] = []
    for child in folder.iterdir():
        if child.name.startswith("."):
            continue
        try:
            st = child.lstat()
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            folders.append(BrowseEntry(child.name, child, "folder"))
        elif stat.S_ISREG(st.st_mode):
            files.append(BrowseEntry(child.name, child, "file", st.st_size))
    folders.sort(key=lambda entry: entry.name.lower())
    files.sort(key=lambda entry: entry.name.lower())
    parent = folder.parent if folder.parent != folder else None
    return BrowseListing(folder, parent, selected, [*folders, *files])


def inspect_path(raw: str = "") -> InspectedPath:
    text = raw.strip()
    if not text:
        return InspectedPath(False, None, None, False)
    try:
        target = Path(text).expanduser()
    except (RuntimeError, ValueError):
        return InspectedPath(False, None, None, False)
    if target.is_dir():
        return InspectedPath(True, "folder", target.resolve(), True)
    if target.is_file():
        return InspectedPath(True, "file", target.resolve(), kind_of(target) is not None)
    return InspectedPath(False, None, None, False)
