"""How much space ffdrive saves: what the scanned places take before and after, by cause (9.1, 9.2, 9.4),
with scenario projections and processing-cost comparison (N5.1).

"After" also holds ffdrive's own data that serves the scanned places (9.4): the slide pictures, speaker thumbnails,
page pictures and embedded figures it keeps for what they hold, the packages that cannot take their file's place
(those that point to a document's pages), the files waiting in the bin, which no space is freed for until they are
purged, the smaller versions clean-up put in storage in place of recordings, and all its tables. Pictures kept only for
files added in the app are left out, as those files are.

Repeated parts, the third cause of 9.2: a slide shown in several files is kept once in ffdrive's own data (8.9).
"repeated slides" says how much that keeps from being stored again. It is not a part of "saved": "before" never held
those pictures, and "after" counts the one kept.
"""

from __future__ import annotations

import stat
from pathlib import Path

from ffdrive.cleanup.compressed import compressed_in, own_bytes
from ffdrive.core.catalogue import Catalogue
from ffdrive.core.kinds import content_kind
from ffdrive.core.models import (PRESENT_STATES, ComputeCost, FileRow, FileSaving, SavingsReport, ScenarioSaving)
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.inventory import Inventory

# Transparent local/enterprise rate constants for N5.1 cost comparison:
COMPUTE_EUR_PER_HOUR = 0.12          # local workstation/on-prem CPU+GPU power & hardware amortisation per hour
STORAGE_EUR_PER_GB_YEAR = 1.80       # enterprise managed SharePoint / replicated team storage (€0.15 / GB / month)
REALTIME_PROCESSING_FACTOR = 0.15    # conservative local speech+slides wall-time share of recording duration
LEVEL_B_BYTES_PER_S = 2_500          # ~9 MB / hour Opus speech audio
LEVEL_A_BYTES_PER_S = 150            # transcript + timings + slide manifest per second
LEVEL_A_BASE_BYTES = 48_000          # slide images & package overhead floor


def savings_report(catalogue: Catalogue, data_dir: Path) -> SavingsReport:
    """What the scanned places take before and after, by cause, with ffdrive's own data counted in "after".

    "Before" counts every file present, never those added in the app. A copy that is not kept takes nothing after.
    A kept file whose content has a smaller package takes the package's size. Every other file keeps its own size,
    and so does a file that cannot be read.
    """
    from ffdrive.cleanup.bin import held_bytes

    not_kept = {copy.id for group in find_duplicates(catalogue) for copy in group.copies[1:]}
    packages = catalogue.package_sizes()  # one query, not one for each of tens of thousands of files
    levels = _package_levels(catalogue)
    flags = {kept.file_id: kept.flag_bytes for kept in compressed_in(catalogue)}
    rows = Inventory(catalogue).files(PRESENT_STATES)
    files = [_saving(row, not_kept, packages, flags) for row in rows]
    before = sum(saving.before_bytes for saving in files)
    scanned = sorted({row.content_id for row in rows if row.content_id is not None})
    bin_held = held_bytes(catalogue)
    in_bin_freed, purged = _cleanup_realized(catalogue)
    own_data = _own_data(catalogue, Path(data_dir), scanned, bin_held) if before else 0  # nothing scanned: nothing to weigh
    repeated = sum((uses - 1) * _regular_size(picture) for picture, uses in catalogue.repeated_pictures(scanned)) \
        if before else 0
    after = sum(saving.after_bytes for saving in files) + own_data
    duplicates = _saved(files, "duplicate")
    smaller = _saved(files, "smaller version")
    compressed_saved = _saved(files, "compressed")
    scenarios = _scenarios(rows, not_kept, packages, levels, before, duplicates, smaller, in_bin_freed + purged)
    best_saved = scenarios[-1].saved_bytes if scenarios else max(0, before - after)
    compute = _compute_cost(catalogue, rows, scanned, packages, best_saved)
    would_free, estimated, open_proposals = _open_proposals(catalogue)
    return SavingsReport(before_bytes=before, after_bytes=after, saved_bytes=before - after,
                         saved_share=(before - after) / before if before else 0.0,
                         by_cause={"duplicates": duplicates,
                                   "smaller versions": smaller,
                                   "precise compression": compressed_saved,  # carried out: freed already
                                   "repeated slides": repeated},  # kept once; not a part of saved_bytes
                         own_data_bytes=own_data, files=files,
                         bin_bytes=bin_held, cleaned_in_bin_freed_bytes=in_bin_freed, purged_bytes=purged,
                         scenarios=scenarios, compute=compute, freed_bytes=in_bin_freed + purged + compressed_saved,
                         would_free_bytes=would_free, would_free_estimated=estimated, open_proposals=open_proposals)


def _saving(row: FileRow, not_kept: set[int], packages: dict[int, int], flags: dict[int, int]) -> FileSaving:
    """What one file takes before and after, and why. `packages` holds each package's size, by content; `flags`
    each compressed file's flag file's size, by file (what it shares is in the store, ffdrive's own data)."""
    after, cause = row.size_bytes, "kept"
    if row.state == "compressed" and row.id in flags:
        after, cause = flags[row.id], "compressed"
    elif row.id in not_kept:
        after, cause = 0, "duplicate"
    elif row.state == "active" and row.content_id is not None:  # a file that cannot be read stays as it is
        package = packages.get(row.content_id)
        if package is not None and package < row.size_bytes:
            after, cause = package, "smaller version"
    return FileSaving(row.path, row.place_name, row.size_bytes, after, cause)


def _saved(files: list[FileSaving], cause: str) -> int:
    """The space a cause saves: what its files take before, less what they take after."""
    return sum(saving.before_bytes - saving.after_bytes for saving in files if saving.cause == cause)


def _package_levels(catalogue: Catalogue) -> dict[int, str | None]:
    rows = catalogue.connection.execute(
        "SELECT id, package_level FROM contents WHERE package_bytes IS NOT NULL"
    ).fetchall()
    return {cid: level for cid, level in rows}


def _open_proposals(catalogue: Catalogue) -> tuple[int, bool, int]:
    """What clean-up's open proposals would free: those proposed or approved and not yet carried out. Also whether
    some of it is an estimate, such as a recording not processed yet, and how many proposals there are."""
    row = catalogue.connection.execute(
        "SELECT COALESCE(SUM(freed_bytes), 0)::bigint, COALESCE(BOOL_OR(freed_estimated), FALSE), COUNT(*) "
        "FROM cleanup_marks WHERE status IN ('proposed', 'approved')").fetchone()
    return int(row[0]), bool(row[1]), int(row[2])


def _cleanup_realized(catalogue: Catalogue) -> tuple[int, int]:
    """(freed_bytes waiting in the bin, freed_bytes already permanently purged)."""
    row = catalogue.connection.execute(
        "SELECT COALESCE(SUM(m.freed_bytes) FILTER (WHERE b.restored_at IS NULL AND b.purged_at IS NULL), 0)::bigint, "
        "       COALESCE(SUM(m.freed_bytes) FILTER (WHERE b.purged_at IS NOT NULL), 0)::bigint "
        "FROM cleanup_bin b JOIN cleanup_marks m ON m.id = b.mark_id"
    ).fetchone()
    return int(row[0]), int(row[1])


def _scenarios(rows: list[FileRow], not_kept: set[int], packages: dict[int, int], levels: dict[int, str | None],
               present_before: int, duplicates: int, measured_smaller: int, already_cleaned: int) -> list[ScenarioSaving]:
    """Three clean-up scenarios (Pitch #3), guaranteed non-decreasing in saved space."""
    baseline = present_before + already_cleaned
    if baseline <= 0:
        return []

    s1_saved = duplicates + already_cleaned
    bal_extra = 0
    max_extra = 0
    bal_est = False
    max_est = False

    for row in rows:
        if row.id in not_kept or row.state != "active" or row.content_id is None:
            continue
        kind = content_kind(row.path)
        pkg = packages.get(row.content_id)
        lvl = levels.get(row.content_id)
        duration = float((row.media_info or {}).get("duration_s") or 0.0)

        if kind == "pdf" and pkg is not None and pkg < row.size_bytes:
            gain = row.size_bytes - pkg
            bal_extra += gain
            max_extra += gain
        elif kind == "recording":
            if pkg is not None and pkg < row.size_bytes:
                if lvl == "B":
                    bal_extra += row.size_bytes - pkg
                    # Level A drops the Opus audio (~2.5 KB/s) while keeping slides & text
                    est_a = max(LEVEL_A_BASE_BYTES, pkg - int(duration * LEVEL_B_BYTES_PER_S * 0.85)) if duration > 0 else pkg
                    max_extra += row.size_bytes - min(pkg, est_a)
                    if est_a < pkg:
                        max_est = True
                else:
                    # Level A package exists: exact for Maximum; Balanced adds ~9 MB/hr for speech sound
                    max_extra += row.size_bytes - pkg
                    est_b = pkg + int(duration * LEVEL_B_BYTES_PER_S) if duration > 0 else pkg
                    if est_b < row.size_bytes:
                        bal_extra += row.size_bytes - est_b
                        if duration > 0:
                            bal_est = True
            elif duration > 0:
                est_a = max(LEVEL_A_BASE_BYTES, int(duration * LEVEL_A_BYTES_PER_S) + LEVEL_A_BASE_BYTES)
                est_b = est_a + int(duration * LEVEL_B_BYTES_PER_S)
                if est_b < row.size_bytes:
                    bal_extra += row.size_bytes - est_b
                    bal_est = True
                if est_a < row.size_bytes:
                    max_extra += row.size_bytes - est_a
                    max_est = True

    s2_saved = min(baseline, max(s1_saved, s1_saved + bal_extra))
    s3_saved = min(baseline, max(s2_saved, s1_saved + max(measured_smaller, max_extra)))

    def _make(key: str, name: str, what: str, saved: int, est: bool) -> ScenarioSaving:
        return ScenarioSaving(
            key=key,
            name=name,
            what=what,
            before_bytes=baseline,
            after_bytes=baseline - saved,
            saved_bytes=saved,
            saved_share=saved / baseline if baseline else 0.0,
            estimated=est,
        )

    return [
        _make("duplicates_only", "1. Conservative — Duplicates & empty files only",
              "Removes extra copies and empty files; every kept file stays in its original format.", s1_saved, False),
        _make("balanced", "2. Balanced — Keep speech audio & lossless PDFs",
              "Also rewrites bloated PDFs losslessly and replaces recordings with slides + text + speech sound (~9 MB/hr).",
              s2_saved, bal_est),
        _make("maximum", "3. Maximum — Text, slides & timings",
              "Replaces recordings with searchable slides, transcript & timings (~99% smaller) plus lossless PDF shrinks.",
              s3_saved, max_est),
    ]


def _compute_cost(catalogue: Catalogue, rows: list[FileRow], scanned: list[int], packages: dict[int, int],
                  best_saved_bytes: int) -> ComputeCost:
    if not scanned:
        return ComputeCost(0, 0.0, 0.0, 0.0, 0.0)
    measured_row = catalogue.connection.execute(
        "SELECT count(*), COALESCE(sum(GREATEST(EXTRACT(EPOCH FROM (span.ended - span.started)), 0.05)), 0.0) "
        "FROM (SELECT DISTINCT ON (content_id) content_id, min(at) AS started, max(at) AS ended "
        "      FROM process_log WHERE content_id = ANY(%s) "
        "      GROUP BY content_id, run_id ORDER BY content_id, max(id) DESC) AS span",
        (scanned,),
    ).fetchone()
    processed_files = int(measured_row[0])
    measured_s = float(measured_row[1])

    seen_unprocessed: set[int] = set()
    unprocessed_s = 0.0
    for row in rows:
        if row.content_id is None or row.content_id in packages or row.content_id in seen_unprocessed:
            continue
        if content_kind(row.path) == "recording":
            seen_unprocessed.add(row.content_id)
            duration = float((row.media_info or {}).get("duration_s") or 0.0)
            unprocessed_s += duration * REALTIME_PROCESSING_FACTOR

    total_s = round(measured_s + unprocessed_s, 2)
    compute_eur = round((total_s / 3600.0) * COMPUTE_EUR_PER_HOUR, 4)
    storage_eur = round((best_saved_bytes / 1_000_000_000.0) * STORAGE_EUR_PER_GB_YEAR, 4)
    return ComputeCost(
        processed_files=processed_files,
        processing_seconds=round(measured_s, 2),
        estimated_total_seconds=total_s,
        compute_cost_eur=compute_eur,
        annual_storage_saved_eur=storage_eur,
    )


def _own_data(catalogue: Catalogue, data_dir: Path, scanned: list[int], bin_held: int) -> int:
    """ffdrive's own data for the scanned places: the pictures and figures it keeps for their contents, their packages
    that cannot take their file's place, the files waiting in the bin, and its tables whole. The other packages are
    not here: they count as each file's "after". Working files are temporary."""
    from ffdrive.cleanup.bin import placed_bytes  # here: clean-up uses this module
    pictures, paged = catalogue.kept_for(scanned)
    pages = data_dir / "pages"  # named <SHA-256 of the file>-<page>.png
    if pages.is_dir():
        pictures |= {page for page in pages.iterdir() if page.name.rsplit("-", 1)[0] in paged}
    return (sum(_regular_size(picture) for picture in pictures) + catalogue.own_package_bytes(scanned)
            + bin_held + placed_bytes(catalogue) + own_bytes(catalogue)[1] + catalogue.own_table_bytes())


def _regular_size(path: Path) -> int:
    """The size of a regular file. A link counts 0, and so does a file gone since its folder was listed."""
    try:
        st = path.lstat()  # a link is not followed
    except FileNotFoundError:  # deleted while counting, such as a picture of results being removed
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0
