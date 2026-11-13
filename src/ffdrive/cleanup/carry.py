from __future__ import annotations

import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from ffdrive.core.catalogue import Catalogue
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
DEFAULT_WAIT = {"delete": timedelta(days=7), "downgrade": timedelta(days=30)}


def approve(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime,
            due_at: datetime | None = None) -> list[Mark]:
    """Approve these proposals, to be carried out on `due_at`; without a day, a deletion waits 7 days and a downgrade
    30. All of them are approved, or none."""
    return _change(catalogue, ids, "proposed", "approved", by_whom, lambda mark: {
        "approved_by": by_whom, "approved_at": now, "due_at": due_at or now + DEFAULT_WAIT[mark.action]})


def decline(catalogue: Catalogue, ids: list[int], by_whom: str) -> list[Mark]:
    """Decline these proposals: the same thing is never proposed again for the same content."""
    return _change(catalogue, ids, "proposed", "declined", by_whom, lambda mark: {})


def cancel(catalogue: Catalogue, ids: list[int], by_whom: str, now: datetime) -> list[Mark]:
    """Cancel approved marks before they are carried out."""
    return _change(catalogue, ids, "approved", "cancelled", by_whom, lambda mark: {"finished_at": now})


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
            marks.set_status(mark_id, to_status, by_whom,
                             {key: str(value) for key, value in changes.items() if key == "due_at"}, **changes)
    return [marks.get(mark_id) for mark_id in ids]


def run_due(catalogue: Catalogue, data_dir: Path, now: datetime, by_whom: str, *,
            shrink: Shrinker | None = None) -> list[Mark]:
    """Carry out every approved mark whose day has come, the earliest first. Each mark is checked again first (N1.1,
    N1.6); one that does not pass fails, and its file stays as it is. What is carried out cannot be taken back: a
    deleted file is gone, and a downgraded one is replaced. One run at a time. Files are made smaller by `shrink`,
    else by the shrinking ffdrive.toml chooses."""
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
                outcome = _carry_out(catalogue, mark, data_dir, shrink)
            except CannotDowngrade as refused:
                marks.set_status(mark.id, "failed", by_whom, {"reason": refused.reason}, finished_at=now,
                                 outcome=refused.reason)
            else:
                actual = ({"freed_bytes": outcome["freed_bytes"], "freed_estimated": False}
                          if "freed_bytes" in outcome else {})
                marks.set_status(mark.id, "done", by_whom, outcome, finished_at=now, outcome=outcome["outcome"],
                                 **actual)
            done.append(marks.get(mark.id))
        return done
    finally:
        marks.release_run_lock()


def _carry_out(catalogue: Catalogue, mark: Mark, data_dir: Path, shrink: Shrinker) -> dict:
    """Carry out one mark and say how it went, after checking the file is still the one marked."""
    if mark.file_id is None:
        raise CannotDowngrade("its place was forgotten since it was marked")
    if mark.action == "delete" and deletes_only_copy(mark):  # N1.1 again: a mark from before the rule never runs
        raise CannotDowngrade(ONLY_COPY)
    if not mark.path.exists():
        started = sum(1 for entry in Marks(catalogue).history(mark.id) if entry.event == "started")
        if started > 1:  # the run before dealt with the file, and stopped before recording it
            return {"outcome": "it was already gone: the run before stopped before recording it"}
        raise CannotDowngrade("the file is no longer there")
    _check_unchanged(mark)
    before = mark.path.stat().st_size
    if mark.action == "delete":
        if mark.keep_path is not None:
            _check_kept(mark)
        mark.path.unlink()
        _removed(catalogue, mark, "deleted in clean-up")
        stays = f"; {mark.keep_path} stays" if mark.keep_path else ""
        return {"outcome": f"deleted{stays}", "freed_bytes": before}
    if mark.level in REPLACING:
        row = Inventory(catalogue).file_by_id(mark.file_id)
        package = checked_package(catalogue, row.content_id if row else None, mark.sha256)
        if package is None:
            raise CannotDowngrade("its package is missing, or does not pass its check")
        # a run that stopped after placing the smaller version, before deleting the recording, placed it already
        placed = _placed_before(mark) or place_package(package[0], mark.path)
        mark.path.unlink()
        _removed(catalogue, mark, f"replaced by {placed.name} in clean-up")
        return {"outcome": f"replaced by {placed.name}", "freed_bytes": before - package[1]}
    return _smaller_in_place(mark, data_dir, before, shrink)


def _check_unchanged(mark: Mark) -> None:
    """The file must still be the one marked: empty if it was, else the same bytes."""
    if mark.sha256 is None:
        if mark.path.stat().st_size != 0:
            raise CannotDowngrade("the file is no longer empty")
    elif sha256_of(mark.path) != mark.sha256:
        raise CannotDowngrade("the file changed since it was marked")


def _placed_before(mark: Mark) -> Path | None:
    """The smaller version a run that stopped had already placed next to the file, if there is one."""
    from ffdrive.processing.package import SUFFIX, package_sha256

    folder = mark.path.parent / f"{mark.path.stem}{SUFFIX}"
    return folder if package_sha256(folder) == mark.sha256 else None


def _removed(catalogue: Catalogue, mark: Mark, note: str) -> None:
    """The file is gone from its place: its row in the catalogue says so at once, without waiting for the next scan,
    and who may find its content in search is worked out again."""
    from ffdrive.search.outbox import queue_contents  # here: outbox uses the modules this one uses

    with catalogue.transaction():
        row = catalogue.connection.execute(
            "UPDATE files SET state = 'removed', note = %s WHERE id = %s RETURNING content_id",
            (note, mark.file_id)).fetchone()
        if row and row[0] is not None:
            queue_contents(catalogue, [row[0]])


def _check_kept(mark: Mark) -> None:
    """Before a copy goes, the copy to keep must still be there with the very same content (N1.1)."""
    if not mark.keep_path.exists():
        raise CannotDowngrade(f"the copy to keep is gone: {mark.keep_path}")
    if sha256_of(mark.keep_path) == mark.sha256:
        return
    kept, removed = (content_fingerprint(p, sha256_of(p)) for p in (mark.keep_path, mark.path))
    if kept.sha256 is None or (kept.method, kept.sha256) != (removed.method, removed.sha256):
        raise CannotDowngrade(f"the copy to keep no longer has the same content: {mark.keep_path}")


def _smaller_in_place(mark: Mark, data_dir: Path, before: int, shrink: Shrinker) -> dict:
    """Make the smaller version in ffdrive's working folder and check it; then it takes the original's place, under
    the same name and in the same format."""
    work = data_dir / "work" / "cleanup" / str(mark.id)
    smaller = work / mark.path.name
    staged = mark.path.parent / f".{mark.path.name}.ffdrive-new"
    try:
        shrink.smaller(content_kind(mark.path), mark.path, smaller, mark.target)
        after = smaller.stat().st_size
        if after >= before:
            raise CannotDowngrade(f"the {mark.target}p version is not smaller ({size(after)})")
        shutil.copyfile(smaller, staged)
        os.replace(staged, mark.path)  # renamed in the same folder: in one step
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staged.unlink(missing_ok=True)
    return {"outcome": f"{size(before)} → {size(after)} at {mark.target}p; the next scan records its new content",
            "freed_bytes": before - after}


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
