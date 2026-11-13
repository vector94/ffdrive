from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal

from ffdrive.core.kinds import kind_of
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory
from ffdrive.db.rules import load_rules
from ffdrive.storage.rules import matching_rule
from ffdrive.storage.scan import record_uploaded_files


class UploadRefused(ValueError):
    pass


@dataclass(frozen=True)
class Upload:
    name: str
    stream: BinaryIO
    important: bool = False
    modified_ms: int | None = None


@dataclass(frozen=True)
class UploadReport:
    place_name: str
    folder: Path
    saved: list[Path]
    skipped: list[tuple[Path, str]]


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


def upload_to_place(catalogue: Catalogue, place_name: str, folder: str, uploads: list[Upload]) -> UploadReport:
    if not uploads:
        raise UploadRefused("choose at least one file to upload")
    relatives = [_relative_path(upload.name) for upload in uploads]
    with catalogue.transaction():
        inventory = Inventory(catalogue)
        inventory.take_scan_lock()
        rules = load_rules(catalogue)
        place_id, root = inventory.place(place_name)
        if not root.is_dir():
            raise NotADirectoryError(f"no such folder: {root}")
        target_folder = _folder_in_place(root, folder)
        written: list[tuple[Path, bool]] = []
        skipped: list[tuple[Path, str]] = []
        for upload, relative in zip(uploads, relatives):
            destination = target_folder / relative
            rule = matching_rule(rules.skip_rules, root, destination)
            if rule is not None:
                skipped.append((destination, rule))
                continue
            _ensure_inside(root, destination.parent)
            actual = _available_path(destination)
            with actual.open("wb") as handle:
                shutil.copyfileobj(upload.stream, handle)
            if upload.modified_ms is not None and upload.modified_ms > 0:
                seconds = upload.modified_ms / 1000
                os.utime(actual, (seconds, seconds))
            written.append((actual, upload.important))
        file_ids = record_uploaded_files(catalogue, place_id, [path for path, _ in written], rules.important_rules)
        for file_id, (_, is_important) in zip(file_ids, written):
            if is_important:
                inventory.set_important(file_id, True)
    return UploadReport(place_name, target_folder, [path for path, _ in written], skipped)


def browse_path(raw: str = "") -> BrowseListing:
    text = raw.strip()
    try:
        target = Path(text).expanduser() if text else Path.home()
    except (RuntimeError, ValueError):
        raise UploadRefused(f"no such file or folder: {text}") from None
    if not target.exists():
        raise UploadRefused(f"no such file or folder: {text}")
    resolved = target.resolve()
    if resolved.is_file():
        folder, selected = resolved.parent, resolved
    elif resolved.is_dir():
        folder, selected = resolved, None
    else:
        raise UploadRefused(f"no such file or folder: {text}")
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
        return InspectedPath(True, "file", target.resolve(), bool(kind_of(target)))
    return InspectedPath(False, None, None, False)


def _folder_in_place(root: Path, folder: str) -> Path:
    parts = _clean_parts(folder, allow_empty=True, what="folder")
    target = root.joinpath(*parts)
    _ensure_inside(root, target)
    return target


def _relative_path(name: str) -> Path:
    parts = _clean_parts(name, allow_empty=False, what="file name")
    return Path(*parts)


def _clean_parts(raw: str, *, allow_empty: bool, what: str) -> tuple[str, ...]:
    text = raw.replace("\\", "/").strip("/")
    if not text:
        if allow_empty:
            return ()
        raise UploadRefused("a file has an empty name")
    parts = PurePosixPath(text).parts
    for part in parts:
        if part in ("", ".", ".."):
            raise UploadRefused(f"the {what} '{raw}' cannot point outside the place")
        if part.startswith("."):
            raise UploadRefused(f"names starting with '.' cannot be uploaded: '{part}'")
    return parts


def _ensure_inside(root: Path, folder: Path) -> None:
    resolved_root = root.resolve()
    current = root
    for part in folder.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise UploadRefused(f"cannot upload through a symbolic link: {current}")
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.resolve().is_relative_to(resolved_root):
        raise UploadRefused(f"{folder} lies outside the place")


def _available_path(destination: Path) -> Path:
    if not destination.exists() and not destination.is_symlink():
        return destination
    stem, suffix = destination.stem, destination.suffix
    number = 2
    while True:
        candidate = destination.with_name(f"{stem} ({number}){suffix}")
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        number += 1
