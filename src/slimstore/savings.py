"""How much space Slimstore saves: what the scanned places take before and after, by cause (9.1, 9.2, 9.4).

"After" also holds Slimstore's own data: its slide pictures, thumbnails, page pictures and tables. Repeated parts,
the third cause of 9.2 (slides stored once, 8.9), come in a later step.
"""

from __future__ import annotations

import stat
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.duplicates import find_duplicates
from slimstore.inventory import Inventory
from slimstore.models import PRESENT_STATES, FileRow, FileSaving, SavingsReport

# What Slimstore keeps in its data folder, besides its tables. Packages count through each file's package size;
# working files are temporary, and files added in the app are not storage.
_OWN_FOLDERS = ("slides", "thumbnails", "pages")


def savings_report(catalogue: Catalogue, data_dir: Path) -> SavingsReport:
    """What the scanned places take before and after, by cause, with Slimstore's own data counted in "after".

    "Before" counts every file present, never those added in the app. A copy that is not kept takes nothing after.
    A kept file whose content has a smaller package takes the package's size. Every other file keeps its own size,
    and so does a file that cannot be read.
    """
    not_kept = {copy.id for group in find_duplicates(catalogue) for copy in group.copies[1:]}
    packages = catalogue.package_sizes()  # one query, not one for each of tens of thousands of files
    files = [_saving(row, not_kept, packages) for row in Inventory(catalogue).files(PRESENT_STATES)]
    own_data = sum(_bytes_under(Path(data_dir) / folder) for folder in _OWN_FOLDERS) + catalogue.own_table_bytes()
    before = sum(saving.before_bytes for saving in files)
    after = sum(saving.after_bytes for saving in files) + own_data
    return SavingsReport(before_bytes=before, after_bytes=after, saved_bytes=before - after,
                         saved_share=(before - after) / before if before else 0.0,
                         by_cause={"duplicates": _saved(files, "duplicate"),
                                   "smaller versions": _saved(files, "smaller version")},
                         own_data_bytes=own_data, files=files)


def _saving(row: FileRow, not_kept: set[int], packages: dict[int, int]) -> FileSaving:
    """What one file takes before and after, and why. `packages` holds each package's size, by content."""
    after, cause = row.size_bytes, "kept"
    if row.id in not_kept:
        after, cause = 0, "duplicate"
    elif row.state == "active" and row.content_id is not None:  # a file that cannot be read stays as it is
        package = packages.get(row.content_id)
        if package is not None and package < row.size_bytes:
            after, cause = package, "smaller version"
    return FileSaving(row.path, row.place_name, row.size_bytes, after, cause)


def _saved(files: list[FileSaving], cause: str) -> int:
    """The space a cause saves: what its files take before, less what they take after."""
    return sum(saving.before_bytes - saving.after_bytes for saving in files if saving.cause == cause)


def _bytes_under(folder: Path) -> int:
    """The total size of the regular files in a folder and its subfolders, or 0 when the folder does not exist."""
    return sum(_regular_size(parent / name) for parent, _, names in folder.walk() for name in names)


def _regular_size(path: Path) -> int:
    """The size of a regular file. A link counts 0, and so does a file gone since its folder was listed."""
    try:
        st = path.lstat()  # a link is not followed
    except FileNotFoundError:  # deleted while counting, such as a picture of results being removed
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0
