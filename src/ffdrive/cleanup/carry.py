from __future__ import annotations

import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup import precise
from ffdrive.cleanup.bin import bin_days, bin_file, move, purge_due, record, write_pointer
from ffdrive.cleanup.marks import REPLACING, CleanupRefused, Mark, Marks
from ffdrive.cleanup.propose import ONLY_COPY, checked_package, deletes_only_copy
from ffdrive.storage.content import content_fingerprint
from ffdrive.storage.inventory import Inventory
from ffdrive.core.kinds import content_kind
from ffdrive.core.probe import sha256_of
from ffdrive.core.readable import size
from ffdrive.engines import configured
from ffdrive.engines.shrink.interface import CannotDowngrade, Shrinker

# How long an approved mark waits before it is carried out, unless the admin gives a day
DEFAULT_WAIT = {"delete": timedelta(days=7), "downgrade": timedelta(days=30), "compress": timedelta(days=30)}


def approve(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime,
            due_at: datetime | None = None) -> list[Mark]:
    """Approve these proposals, to be carried out on `due_at`; without a day, a deletion waits 7 days and a downgrade
    30. All of them are approved, or none."""
    return _change(catalogue, ids, "proposed", "approved", by_whom, lambda mark: {
        "approved_by": by_whom, "approved_at": now, "due_at": due_at or now + DEFAULT_WAIT[mark.action]})


def decline(catalogue: Catalogue, ids: list[int], by_whom: str, *,
            ask_again_at: datetime | None = None) -> list[Mark]:
    """Decline these proposals: the same thing is never proposed again for the same content, or nothing is proposed
    for the file until `ask_again_at`."""
    extra = {"ask_again_at": ask_again_at} if ask_again_at is not None else {}
    return _change(catalogue, ids, "proposed", "declined", by_whom, lambda mark: dict(extra))


def cancel(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime) -> list[Mark]:
    """Cancel approved marks before they are carried out."""
    return _change(catalogue, ids, "approved", "cancelled", by_whom, lambda mark: {"finished_at": now})


def expedite(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime) -> list[Mark]:
    """Make approved marks due right now, so the next clean-up run carries them out without waiting."""
    marks = Marks(catalogue)
    with catalogue.transaction():
        for mark_id in ids:
            mark = marks.get(mark_id)
            if mark.status != "approved":
                raise CleanupRefused(f"mark {mark_id} is {mark.status}; only an approved mark can be brought forward")
            marks.set_status(mark_id, "approved", by_whom, {"due_at": str(now)}, due_at=now)
    return [marks.get(mark_id) for mark_id in ids]


def _change(catalogue: Catalogue, ids: list[int], from_status: str, to_status: str, by_whom: str, fields) -> list[Mark]:
    marks = Marks(catalogue)
    with catalogue.transaction():
        for mark_id in ids:
            mark = marks.get(mark_id)
            if mark.status != from_status:
                raise CleanupRefused(f"mark {mark_id} is {mark.status}; only a {from_status} mark can be {to_status}")
            if to_status == "approved" and deletes_only_copy(mark):  # N1.1; only a mark from before the rule can
                raise CleanupRefused(f"mark {mark_id} would delete the only copy of {mark.path.name}: ffdrive never "
                                     "deletes the only copy")
            changes = fields(mark)
            marks.set_status(
                mark_id,
                to_status,
                by_whom,
                {key: str(value) for key, value in changes.items() if key in ("due_at", "ask_again_at")},
                **changes,
            )
    return [marks.get(mark_id) for mark_id in ids]


def run_due(catalogue: Catalogue, data_dir: Path, now: datetime, by_whom: str, *,
            shrink: Shrinker | None = None) -> list[Mark]:
    """Carry out every approved mark whose day has come, the earliest first, then purge what the bin has kept long
    enough. Each mark is checked again first (N1.1, N1.6); one that does not pass fails, and its file stays as it is.
    What clean-up takes out of storage goes into the bin, where it can be restored until it is purged (8.6). One run
    at a time. Files are made smaller by `shrink`, else by the shrinking ffdrive.toml chooses."""
    shrink = shrink or configured().shrink
    marks = Marks(catalogue)
    if not marks.take_run_lock():
        raise CleanupRefused("a clean-up run is already going on")
    try:
        data_dir = Path(data_dir).resolve()
        done = []
        for mark in marks.due(now):
            marks.note(mark.id, "started", by_whom, {})
            try:
                outcome = _carry_out(catalogue, mark, data_dir, now, shrink)
            except CannotDowngrade as refused:
                marks.set_status(mark.id, "failed", by_whom, {"reason": refused.reason}, finished_at=now,
                                 outcome=refused.reason)
            else:
                actual = ({"freed_bytes": outcome["freed_bytes"], "freed_estimated": False}
                          if "freed_bytes" in outcome else {})
                marks.set_status(mark.id, "done", by_whom, outcome, finished_at=now, outcome=outcome["outcome"],
                                 **actual)
            done.append(marks.get(mark.id))
        purge_due(catalogue, now, by_whom)
        precise.prune_stores(catalogue, now)  # chunks no flag file names any more, after a file was put back or removed
        return done
    finally:
        marks.release_run_lock()


def _carry_out(catalogue: Catalogue, mark: Mark, data_dir: Path, now: datetime, shrink: Shrinker) -> dict:
    """Carry out one mark and say how it went, after checking the file is still the one marked. A run that stopped
    after moving the file into the bin, before recording it, is picked up where it stopped."""
    if mark.file_id is None:
        raise CannotDowngrade("its place was forgotten since it was marked")
    if mark.action == "delete" and deletes_only_copy(mark):  # N1.1 again: a mark from before the rule never runs
        raise CannotDowngrade(ONLY_COPY)
    if mark.action == "compress":  # the original goes into no bin: its flag file rebuilds it whenever it is opened
        if not mark.path.exists():
            started = sum(1 for entry in Marks(catalogue).history(mark.id) if entry.event == "started")
            if started > 1:  # the run before dealt with the file, and stopped before recording it
                return precise.finish_before(catalogue, mark, now)
            raise CannotDowngrade("the file is no longer there")
        _check_unchanged(mark)
        return precise.compress(catalogue, mark, data_dir, now)
    binned = bin_file(data_dir, mark)
    resumed = not mark.path.exists() and binned.is_file() and _is_the_file_marked(binned, mark)
    if not mark.path.exists() and not resumed:
        started = sum(1 for entry in Marks(catalogue).history(mark.id) if entry.event == "started")
        if started > 1:  # the run before dealt with the file, and stopped before recording it
            return {"outcome": "it was already gone: the run before stopped before recording it"}
        raise CannotDowngrade("the file is no longer there")
    if not resumed:
        _check_unchanged(mark)
    before = (binned if resumed else mark.path).stat().st_size
    if mark.action == "delete":
        kept_target = mark.keep_path
        if mark.why == "subclip" or mark.keep_offset_s is not None:
            kept_target = _check_subclip_kept(catalogue, mark)
            same_bytes = True
        else:
            same_bytes = _check_kept(mark, binned if resumed else mark.path) if mark.keep_path is not None else True
        if not resumed:
            move(mark.path, binned)
        pointer = None
        if mark.keep_path is not None:  # a copy or sub-clip: whoever looks for it finds a pointer to what is kept (8.5)
            kept_place = Marks(catalogue).kept_files({mark.keep_file_id}).get(mark.keep_file_id, (None, 0))[0]
            saved_with = () if same_bytes else Inventory(catalogue).file_by_id(mark.file_id).left_out
            pointer = write_pointer(
                mark,
                kept_place,
                now,
                now + timedelta(days=bin_days(catalogue)["copies"]),
                saved_with,
                kept_target=kept_target,
                offset_s=mark.keep_offset_s,
                end_s=mark.keep_end_s,
            )
        _binned(catalogue, mark, "copy", binned, now, pointer=pointer)
        said = f"; {pointer.name} points to {kept_target}" if pointer else ""
        return {"outcome": f"moved to the bin{said}", "freed_bytes": before}
    if mark.level in REPLACING:
        row = Inventory(catalogue).file_by_id(mark.file_id)
        package = checked_package(catalogue, row.content_id if row else None, mark.sha256)
        if package is None:
            raise CannotDowngrade("its package is missing, or does not pass its check")
        placed = (_placed_before(mark) if resumed else None) or place_package(package[0], mark.path)
        if not resumed:
            move(mark.path, binned)
        _binned(catalogue, mark, "replaced", binned, now, placed=placed)
        return {"outcome": f"replaced by {placed.name}; the recording is in the bin",
                "freed_bytes": before - package[1]}
    return _smaller_in_place(catalogue, mark, data_dir, before, now, shrink)


def _check_unchanged(mark: Mark) -> None:
    """The file must still be the one marked: empty if it was, else the same bytes."""
    if mark.sha256 is None:
        if mark.path.stat().st_size != 0:
            raise CannotDowngrade("the file is no longer empty")
    elif sha256_of(mark.path) != mark.sha256:
        raise CannotDowngrade("the file changed since it was marked")


def _is_the_file_marked(path: Path, mark: Mark) -> bool:
    return path.stat().st_size == 0 if mark.sha256 is None else sha256_of(path) == mark.sha256


def _placed_before(mark: Mark) -> Path | None:
    """The smaller version a run that stopped had already placed next to the file, if there is one."""
    from ffdrive.processing.package import SUFFIX, package_sha256

    folder = mark.path.parent / f"{mark.path.stem}{SUFFIX}"
    return folder if package_sha256(folder) == mark.sha256 else None


def _binned(catalogue: Catalogue, mark: Mark, kind: str, binned: Path, now: datetime, *, pointer: Path | None = None,
            placed: Path | None = None, placed_sha256: str | None = None) -> None:
    """Record the file in the bin. When nothing of it is left in its place, its row in the catalogue says it is in the
    bin, and who may find its content in search is worked out again (Stage 2)."""
    from ffdrive.search.outbox import queue_contents  # here: outbox uses the modules this one uses

    with catalogue.transaction():
        record(catalogue, mark, kind, binned, now, pointer=pointer, placed=placed, placed_sha256=placed_sha256)
        if placed_sha256 is None:  # not a smaller file made in its place, which keeps its row until the next scan
            row = catalogue.connection.execute(
                "UPDATE files SET state = 'binned', note = 'moved to the bin in clean-up' WHERE id = %s "
                "RETURNING content_id", (mark.file_id,)).fetchone()
            if row and row[0] is not None:
                queue_contents(catalogue, [row[0]])


def _check_subclip_kept(catalogue: Catalogue, mark: Mark) -> Path:
    """Before a sub-clip goes into the bin, verify its parent recording is still kept with a passing package — either
    as the original recording on disk or as the `.ffdrive` package placed in clean-up."""
    if mark.keep_path is None:
        raise CannotDowngrade("no parent recording is recorded for this sub-clip")
    parent_row = Inventory(catalogue).file_by_id(mark.keep_file_id) if mark.keep_file_id is not None else None
    parent_cid = parent_row.content_id if parent_row is not None else None
    parent_sha = parent_row.sha256 if parent_row is not None else None

    if mark.keep_path.exists():
        if parent_sha is not None and sha256_of(mark.keep_path) != parent_sha:
            raise CannotDowngrade(f"the parent recording changed since verification: {mark.keep_path}")
        if checked_package(catalogue, parent_cid, parent_sha) is None:
            raise CannotDowngrade(f"the parent recording's verified package is missing: {mark.keep_path}")
        return mark.keep_path

    # Parent recording may have been replaced by its `.ffdrive` package in the same clean-up batch.
    if mark.keep_file_id is not None:
        placed_row = catalogue.connection.execute(
            "SELECT b.placed_path FROM cleanup_bin b JOIN cleanup_marks m ON m.id = b.mark_id "
            "WHERE m.file_id = %s AND b.restored_at IS NULL AND b.purged_at IS NULL AND b.placed_path IS NOT NULL "
            "ORDER BY b.binned_at DESC LIMIT 1",
            (mark.keep_file_id,),
        ).fetchone()
        if placed_row and placed_row[0]:
            placed = Path(placed_row[0])
            index_html = placed / "index.html"
            if index_html.is_file():
                return index_html
            if (placed / "manifest.json").is_file():
                return placed
    raise CannotDowngrade(f"the parent recording is gone: {mark.keep_path}")


def _check_kept(mark: Mark, this_copy: Path) -> bool:
    """Before a copy goes, the copy to keep must still be there with the very same content (N1.1). Returns whether
    their bytes are the same too."""
    if not mark.keep_path.exists():
        raise CannotDowngrade(f"the copy to keep is gone: {mark.keep_path}")
    if sha256_of(mark.keep_path) == mark.sha256:
        return True
    kept, removed = (content_fingerprint(p, sha256_of(p)) for p in (mark.keep_path, this_copy))
    if kept.sha256 is None or (kept.method, kept.sha256) != (removed.method, removed.sha256):
        raise CannotDowngrade(f"the copy to keep no longer has the same content: {mark.keep_path}")
    return False


def _smaller_in_place(catalogue: Catalogue, mark: Mark, data_dir: Path, before: int, now: datetime,
                      shrink: Shrinker) -> dict:
    """Make the smaller version in ffdrive's working folder and check it; then the original goes into the bin and the
    smaller one takes its name and format. If that last step fails, the original is put back."""
    work = data_dir / "work" / "cleanup" / str(mark.id)
    smaller = work / mark.path.name
    staged = mark.path.parent / f".{mark.path.name}.ffdrive-new"
    try:
        shrink.smaller(content_kind(mark.path), mark.path, smaller, mark.target)
        after = smaller.stat().st_size
        if after >= before:
            raise CannotDowngrade(f"the {mark.target}p version is not smaller ({size(after)})")
        shutil.copyfile(smaller, staged)
        binned = bin_file(data_dir, mark)
        move(mark.path, binned)
        try:
            os.replace(staged, mark.path)  # renamed in the same folder: in one step
        except OSError:
            move(binned, mark.path)
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staged.unlink(missing_ok=True)
    _binned(catalogue, mark, "replaced", binned, now, placed=mark.path, placed_sha256=sha256_of(mark.path))
    return {"outcome": f"{size(before)} → {size(after)} at {mark.target}p; the next scan records its new content; "
                       "the original is in the bin", "freed_bytes": before - after}


def place_package(package: Path, original: Path) -> Path:
    """Copy a package, a recording's smaller version, into the original file's folder, named after the file, such
    as Kick off.ffdrive next to Kick off.mp4; when something else has that name already, a number is added after
    the name. It is copied as a hidden folder first, and gets its real name once every file's size is checked."""
    from ffdrive.processing.package import SUFFIX

    destination = original.parent / f"{original.stem}{SUFFIX}"
    number = 2
    while destination.exists():
        destination = original.parent / f"{original.stem} ({number}){SUFFIX}"
        number += 1
    building = original.parent / f".{destination.name}.ffdrive-new"
    if building.exists():
        shutil.rmtree(building)
    shutil.copytree(package, building)
    sizes = {p.relative_to(package): p.stat().st_size for p in package.rglob("*") if p.is_file()}
    copied = {p.relative_to(building): p.stat().st_size for p in building.rglob("*") if p.is_file()}
    if copied != sizes:
        shutil.rmtree(building)
        raise CannotDowngrade("the package could not be copied next to the file")
    building.rename(destination)
    return destination
