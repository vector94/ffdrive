"""How much space Slimstore saves: what the scanned places take before and after, by cause (9.1, 9.2, 9.4).

"After" also holds Slimstore's own data: its slide pictures, thumbnails and tables. Repeated parts, the third cause
of 9.2 (slides stored once, 8.9), come in a later step.
"""

from __future__ import annotations

import stat
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.duplicates import find_duplicates
from slimstore.inventory import Inventory
from slimstore.models import FileRow, FileSaving, SavingsReport

_PRESENT = ("active", "empty", "unreadable")  # every file that takes space in its place, read or not
_OWN_FOLDERS = ("slides", "thumbnails")  # what Slimstore keeps in its data folder, besides its tables


def savings_report(catalogue: Catalogue, data_dir: Path) -> SavingsReport:
    """What the scanned places take before and after, by cause, with Slimstore's own data counted in "after".

    "Before" counts every file present, never those added in the app. A copy that is not kept takes nothing after.
    A kept file whose content has a smaller package takes the package's size. Every other file keeps its own size,
    and so does a file that cannot be read.
    """
    not_kept = {copy.id for group in find_duplicates(catalogue) for copy in group.copies[1:]}
    files = [_saving(catalogue, row, not_kept) for row in Inventory(catalogue).files(_PRESENT)]
    own_data = sum(_bytes_under(Path(data_dir) / folder) for folder in _OWN_FOLDERS) + catalogue.own_table_bytes()
    before = sum(saving.before_bytes for saving in files)
    after = sum(saving.after_bytes for saving in files) + own_data
    return SavingsReport(before_bytes=before, after_bytes=after, saved_bytes=before - after,
                         saved_share=(before - after) / before if before else 0.0,
                         by_cause={"duplicates": _saved(files, "duplicate"),
                                   "smaller versions": _saved(files, "smaller version")},
                         own_data_bytes=own_data, files=files)


def _saving(catalogue: Catalogue, row: FileRow, not_kept: set[int]) -> FileSaving:
    """What one file takes before and after, and why."""
    after, cause = row.size_bytes, "kept"
    if row.id in not_kept:
        after, cause = 0, "duplicate"
    elif row.state == "active" and row.content_id is not None:  # a file that cannot be read stays as it is
        package = catalogue.package_of(row.content_id)
        if package is not None and package[1] < row.size_bytes:
            after, cause = package[1], "smaller version"
    return FileSaving(row.path, row.place_name, row.size_bytes, after, cause)


def _saved(files: list[FileSaving], cause: str) -> int:
    """The space a cause saves: what its files take before, less what they take after."""
    return sum(saving.before_bytes - saving.after_bytes for saving in files if saving.cause == cause)


def _bytes_under(folder: Path) -> int:
    """The total size of the regular files in a folder and its subfolders, or 0 when the folder does not exist."""
    found = ((parent / name).lstat() for parent, _, names in folder.walk() for name in names)  # links not followed
    return sum(st.st_size for st in found if stat.S_ISREG(st.st_mode))
