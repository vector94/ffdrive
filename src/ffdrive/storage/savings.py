"""How much space ffdrive saves: what the scanned places take before and after, by cause (9.1, 9.2, 9.4).

"After" also holds ffdrive's own data that serves the scanned places (9.4): the slide pictures, speaker thumbnails,
page pictures and embedded figures it keeps for what they hold, the packages that cannot take their file's place
(those that point to a document's pages), the files waiting in the bin, which no space is freed for until they are
purged, the smaller versions clean-up put in storage in place of recordings, and all its tables. Pictures kept only for files added in the app are left out, as those files are.

Repeated parts, the third cause of 9.2: a slide shown in several files is kept once in ffdrive's own data (8.9).
"repeated slides" says how much that keeps from being stored again. It is not a part of "saved": "before" never held
those pictures, and "after" counts the one kept.
"""

from __future__ import annotations

import stat
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import PRESENT_STATES, FileRow, FileSaving, SavingsReport

def savings_report(catalogue: Catalogue, data_dir: Path) -> SavingsReport:
    """What the scanned places take before and after, by cause, with ffdrive's own data counted in "after".

    "Before" counts every file present, never those added in the app. A copy that is not kept takes nothing after.
    A kept file whose content has a smaller package takes the package's size. Every other file keeps its own size,
    and so does a file that cannot be read.
    """
    not_kept = {copy.id for group in find_duplicates(catalogue) for copy in group.copies[1:]}
    packages = catalogue.package_sizes()  # one query, not one for each of tens of thousands of files
    rows = Inventory(catalogue).files(PRESENT_STATES)
    files = [_saving(row, not_kept, packages) for row in rows]
    before = sum(saving.before_bytes for saving in files)
    scanned = sorted({row.content_id for row in rows if row.content_id is not None})
    own_data = _own_data(catalogue, Path(data_dir), scanned) if before else 0  # nothing scanned: nothing to weigh
    repeated = sum((uses - 1) * _regular_size(picture) for picture, uses in catalogue.repeated_pictures(scanned)) \
        if before else 0
    after = sum(saving.after_bytes for saving in files) + own_data
    return SavingsReport(before_bytes=before, after_bytes=after, saved_bytes=before - after,
                         saved_share=(before - after) / before if before else 0.0,
                         by_cause={"duplicates": _saved(files, "duplicate"),
                                   "smaller versions": _saved(files, "smaller version"),
                                   "repeated slides": repeated},  # kept once; not a part of saved_bytes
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


def _own_data(catalogue: Catalogue, data_dir: Path, scanned: list[int]) -> int:
    """ffdrive's own data for the scanned places: the pictures and figures it keeps for their contents, their packages
    that cannot take their file's place, the files waiting in the bin, and its tables whole. The other packages are
    not here: they count as each file's "after". Working files are temporary."""
    from ffdrive.cleanup.bin import held_bytes, placed_bytes  # here: clean-up uses this module
    pictures, paged = catalogue.kept_for(scanned)
    pages = data_dir / "pages"  # named <SHA-256 of the file>-<page>.png
    if pages.is_dir():
        pictures |= {page for page in pages.iterdir() if page.name.rsplit("-", 1)[0] in paged}
    return (sum(_regular_size(picture) for picture in pictures) + catalogue.own_package_bytes(scanned)
            + held_bytes(catalogue) + placed_bytes(catalogue) + catalogue.own_table_bytes())


def _regular_size(path: Path) -> int:
    """The size of a regular file. A link counts 0, and so does a file gone since its folder was listed."""
    try:
        st = path.lstat()  # a link is not followed
    except FileNotFoundError:  # deleted while counting, such as a picture of results being removed
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0
