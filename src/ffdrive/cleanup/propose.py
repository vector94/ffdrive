from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup import precise
from ffdrive.cleanup.marks import KEPT, REPLACING, Mark, Marks, Proposal, describe
from ffdrive.cleanup.measure import STEPS, pdf_pictures, picture_size, step_below
from ffdrive.cleanup.rules import CleanupRules, cleanup_rules, is_protected_important
from ffdrive.storage.duplicates import find_duplicates
from ffdrive.storage.importance import update_importance
from ffdrive.storage.inventory import Inventory
from ffdrive.core.kinds import content_kind
from ffdrive.storage.large import LARGE_BYTES, MEDIA_INFO_VERSION, is_large
from ffdrive.core.models import DuplicateGroup, FileRow
from ffdrive.processing.package import SUFFIX, package_level, package_sha256
from ffdrive.core.readable import clock, size, span
from ffdrive.core.probe import UnreadableMediaError, video_size
from ffdrive.engines import configured
from ffdrive.engines.shrink.interface import CannotDowngrade

FFDRIVE = "ffdrive"  # what proposed_by says for a mark ffdrive proposed itself
UNCHANGED_DAYS = 365  # a file not changed for this long looks no longer important
LEAVE_ALONE_FROM = 0.5  # a large file of at least this importance is left alone; below it, a downgrade is proposed
ENOUGH_SAVED = 0.25  # a recording shrunk one size must save at least this share, or its smaller version replaces it
PROCESSING_STEPS = ("speech", "slides", "package")  # these are all done when a recording's package passes its check
# N1.1: the tool never deletes the only copy of any information. An empty file holds none, so it may go.
ONLY_COPY = "it is the only copy of its content: ffdrive never deletes it"
LAST_COPY = "every other copy is already marked for deletion, so it is the last one: ffdrive never deletes it"


class MarkRefused(Exception):
    """A mark the admin asks for cannot be made. `reason` says why, for people."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class RefreshReport(NamedTuple):
    added: int
    updated: int
    withdrawn: int


def checked_package(catalogue: Catalogue, content_id: int | None, sha256: str | None) -> tuple[Path, int] | None:
    """This content's package that passes its check, and its size; None when there is none. The check: the package
    was made from this file (the SHA-256 in its manifest is the same), every picture the manifest names is there,
    and for a recording every processing step is done (N1.6)."""
    if content_id is None or sha256 is None:
        return None
    found = catalogue.package_of(content_id)
    if found is None or package_sha256(found[0]) != sha256:
        return None
    package, package_bytes = found
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    named = ([s["image"] for s in manifest["slides"] if "image" in s]
             + [s["thumbnail"] for s in manifest["speaker_only"] if s["thumbnail"]]
             + [f["image"] for f in manifest["figures"]])
    if not all((package / name).is_file() for name in named):
        return None
    if manifest["source"]["kind"] == "recording" and not all(
            catalogue.step_done(content_id, step) for step in PROCESSING_STEPS):
        return None
    return package, package_bytes


def find_proposals(catalogue: Catalogue, now: datetime, unchanged_days: int | None = None,
                   large_bytes: dict[str, int] | None = None, *, rules: CleanupRules | None = None) -> list[Proposal]:
    """Everything ffdrive proposes for the scanned places: delete the exact copies not kept, and empty files;
    downgrade large files of low importance and files not changed for a long time. Every copy in a duplicate group,
    the one kept too, is dealt with in its group only and never proposed for a downgrade. It only reads files and
    changes nothing (N1.5). A file that cannot be read (8.8), or one protected as important or by rule (6.1, 6.2), is
    never proposed. `large_bytes` is the size from which a file of each kind counts as large."""
    active_rules = rules or cleanup_rules(catalogue)
    days = active_rules.unchanged_days if unchanged_days is None else unchanged_days
    sizes = active_rules.large_bytes if large_bytes is None else large_bytes
    leave_alone = active_rules.leave_alone_from
    proposals: list[Proposal] = []
    grouped: set[int] = set()
    deleting: set[int] = set()
    for group in find_duplicates(catalogue):
        grouped.update(copy.id for copy in group.copies)
        for copy in group.copies[1:]:
            if not is_protected_important(copy, active_rules):
                proposals.append(_copy_proposal(copy, group, "copy"))
                deleting.add(copy.id)
    from ffdrive.processing.subclips import MIN_MATCHED_SHARE, MAX_UNMATCHED_ACTIVE_S, list_subclips

    for sub in list_subclips(catalogue, refresh=True):
        if sub.ready_to_clean and sub.child_file.id not in grouped and sub.parent_file.id not in deleting:
            grouped.add(sub.child_file.id)
            if not is_protected_important(sub.child_file, active_rules):
                proposals.append(_subclip_proposal(sub, "subclip"))
                deleting.add(sub.child_file.id)
        elif (sub.quality_ok and sub.matched_share >= MIN_MATCHED_SHARE
              and sub.max_unmatched_s <= MAX_UNMATCHED_ACTIVE_S):
            # Contained in a parent recording that is not processed yet: hold off shrinking it separately.
            grouped.add(sub.child_file.id)
    rows = Inventory(catalogue).files(("active", "empty"))
    protected = {row.id for row in rows if is_protected_important(row, active_rules)}
    for row in rows:
        if row.id in protected:
            continue
        if row.state == "empty":
            proposals.append(_empty_proposal(row, "empty"))
        elif row.id not in grouped:
            downgrade = _downgrade(catalogue, row, now, days, sizes, leave_alone)
            if downgrade is not None:
                proposals.append(downgrade)
    # the last resort: old text and slide files whose chapters repeat, and that nothing above frees
    taken = grouped | protected | {proposal.file_id for proposal in proposals}
    proposals += precise.proposals(catalogue, active_rules,
                                   precise.candidates(catalogue, active_rules, now, rows, taken))
    return proposals


def refresh_proposals(catalogue: Catalogue, now: datetime, unchanged_days: int | None = None,
                      large_bytes: dict[str, int] | None = None, *, unattended: bool = False) -> RefreshReport:
    """Bring ffdrive's proposals up to date: add the new ones, give those that still hold the latest numbers, and
    withdraw those that no longer hold. The admin's own marks, approved marks and things declined before are left
    alone."""
    marks = Marks(catalogue)
    update_importance(catalogue, now)
    active_rules = cleanup_rules(catalogue)
    proposals = find_proposals(catalogue, now, unchanged_days, large_bytes, rules=active_rules)
    added = updated = withdrawn = 0
    with catalogue.transaction():
        open_marks = marks.open_marks()
        later = marks.asked_later(now)
        wanted: set[int] = set()
        for proposal in proposals:
            kept = open_marks.get(proposal.keep_file_id)
            if proposal.path in later or marks.declined(proposal) or (kept is not None and kept.action == "delete"):
                continue  # asked again later, declined before, or the copy to keep is itself marked for deletion
            wanted.add(proposal.file_id)
            existing = open_marks.get(proposal.file_id)
            if existing is not None and (existing.status != "proposed" or existing.proposed_by != FFDRIVE
                                         or existing.changed_by is not None):
                continue  # approved marks, the admin's own marks and marks the admin changed are left alone
            if existing is not None and (existing.action, existing.level, existing.target, existing.why) == (
                    proposal.action, proposal.level, proposal.target, proposal.why):
                marks.refresh(existing.id, proposal)
                if proposal.why == "subclip" and active_rules.auto_approve_subclips and not unattended:
                    marks.set_status(
                        existing.id, "approved", FFDRIVE,
                        {"policy": "auto_approve_subclips", "due_at": str(now)},
                        approved_by=FFDRIVE, approved_at=now, due_at=now,
                    )
                updated += 1
                continue
            if existing is not None:
                marks.set_status(existing.id, "withdrawn", FFDRIVE, {"replaced by": proposal.reason})
                withdrawn += 1
            created = marks.add(proposal, FFDRIVE)
            if proposal.why == "subclip" and active_rules.auto_approve_subclips and not unattended:
                marks.set_status(
                    created.id, "approved", FFDRIVE,
                    {"policy": "auto_approve_subclips", "due_at": str(now)},
                    approved_by=FFDRIVE, approved_at=now, due_at=now,
                )
            added += 1
        for file_id, mark in open_marks.items():
            if (mark.status == "proposed" and mark.proposed_by == FFDRIVE and mark.changed_by is None
                    and file_id not in wanted):
                marks.set_status(mark.id, "withdrawn", FFDRIVE, {"reason": "no longer applies"})
                withdrawn += 1
            elif (mark.status == "approved" and mark.why == "subclip" and mark.approved_by == FFDRIVE
                  and file_id not in wanted):
                marks.set_status(mark.id, "cancelled", FFDRIVE, {"reason": "parent verification no longer holds"},
                                 finished_at=now, outcome="cancelled because parent verification no longer holds")
                withdrawn += 1
        for mark in marks.orphaned_proposals(FFDRIVE):
            marks.set_status(mark.id, "withdrawn", FFDRIVE, {"reason": "no longer applies"})
            withdrawn += 1
    return RefreshReport(added, updated, withdrawn)


def file_at(catalogue: Catalogue, path: Path) -> FileRow:
    """The file at this path in a scanned place."""
    wanted = Path(path).expanduser().resolve()
    row = next((r for r in Inventory(catalogue).files(("active", "empty", "unreadable")) if r.path == wanted), None)
    if row is None:
        raise MarkRefused(f"{wanted} is not a file found in a scanned place")
    return row


def admin_proposal(catalogue: Catalogue, path: Path, action: str, level: str | None, target: int | None,
                   now: datetime) -> Proposal:
    """Something the admin wants done, checked first: a level only for a file it can be made from, and only one
    unfinished mark per file. Deleting the only copy, or the last copy not marked for deletion, is refused (N1.1)."""
    row = file_at(catalogue, path)
    if row.state == "unreadable":
        raise MarkRefused(f"it cannot be read ({row.note}); the admin decides about it outside ffdrive")
    open_marks = Marks(catalogue).open_marks()
    if row.id in open_marks:
        raise MarkRefused(f"it already has a mark that is not finished: #{open_marks[row.id].id}")
    if action == "delete":
        proposal = _delete(catalogue, row, open_marks, "admin")
    else:
        proposal = _level(catalogue, row, level, target, "admin", ["marked by the admin"])
    if isinstance(proposal, str):
        raise MarkRefused(proposal)
    return proposal


def replacement_level(catalogue: Catalogue, path: Path) -> str:
    """The level at which a recording would be replaced by its smaller version: the one that version keeps, A or B;
    A when it has none yet, and the proposal then says it needs processing first."""
    wanted = Path(path).expanduser().resolve()
    row = next((r for r in Inventory(catalogue).files(("active",)) if r.path == wanted), None)
    package = checked_package(catalogue, row.content_id, row.sha256) if row is not None else None
    return (package_level(package[0]) or "A") if package is not None else "A"


def deletes_only_copy(mark: Proposal | Mark) -> bool:
    """Whether a mark would delete the only copy of its content: a deletion of a file that is not empty, with no
    other copy kept. ffdrive never carries one out (N1.1); one can only exist if made before that rule. The
    administrator's own decision to delete every copy of a group of duplicates ('all_copies') is not one."""
    return mark.action == "delete" and mark.keep_path is None and mark.sha256 is not None and mark.why != "all_copies"


def copy_decisions(catalogue: Catalogue, keep: dict[int, bool], by_whom: str, now: datetime) -> list[int]:
    """Apply the administrator's decisions on groups of duplicates, made on the Clean-up page and sent only when
    approved: `keep` says, for each copy shown, whether it is kept. A copy kept that ffdrive proposed for deletion has
    that proposal declined, so it is not proposed again. A copy not kept gets a deletion mark, ready to approve,
    keeping a copy that stays: ffdrive's copy when it stays, else the first one left in keep order. With no copy kept,
    every copy is deleted (why 'all_copies'): ffdrive never proposes that itself (N1.1), only the administrator decides
    it. A copy of the group not shown, such as one scanned since, stays. Returns the ids of the marks to approve."""
    groups = {copy.id: group for group in find_duplicates(catalogue) for copy in group.copies}
    if missing := [file_id for file_id in keep if file_id not in groups]:
        raise MarkRefused(f"file {missing[0]} has no other copy in the scanned places any more; find proposals again")
    marks = Marks(catalogue)
    open_marks = marks.open_marks()
    ids = []
    with catalogue.transaction():
        for group in {id(groups[file_id]): groups[file_id] for file_id in keep}.values():
            left = [copy for copy in group.copies if keep.get(copy.id, True)]
            kept = (group.keep if group.keep in left else left[0]) if left else None
            for copy in group.copies:
                mark = open_marks.get(copy.id)
                if keep.get(copy.id, True):
                    if mark is not None and mark.status == "proposed":
                        marks.set_status(mark.id, "declined", by_whom, {"reason": "kept by the administrator"})
                    continue
                if mark is not None and mark.status != "proposed":  # approved already: it stays as approved
                    continue
                if mark is not None and kept is not None and mark.action == "downgrade":
                    if mark.keep_file_id != kept.id:
                        updated = replace(
                            Proposal(mark.file_id, mark.path, mark.place_name, mark.sha256, mark.size_bytes,
                                     mark.action, mark.level, mark.target, kept.id, kept.path, mark.why,
                                     mark.reason, mark.effects, mark.freed_bytes, mark.freed_estimated)
                        )
                        mark = marks.change(mark, updated, by_whom, now)
                    ids.append(mark.id)
                    continue
                proposal = _copy_proposal(copy, group, "copy" if mark is None else mark.why, keep=kept) if kept \
                    else _all_copies_proposal(copy, group)
                if mark is not None and kept is None:  # its proposal kept a copy: every copy goes now
                    marks.set_status(mark.id, "withdrawn", by_whom, {"reason": "every copy is deleted"})
                    mark = None
                if mark is None:
                    mark = marks.add(proposal, by_whom)
                elif (mark.action, mark.keep_file_id) != ("delete", kept.id):
                    mark = marks.change(mark, proposal, by_whom, now)
                ids.append(mark.id)
    return ids


def _all_copies_proposal(copy: FileRow, group: DuplicateGroup) -> Proposal:
    return Proposal(copy.id, copy.path, copy.place_name, copy.sha256, copy.size_bytes, "delete", None, None, None,
                    None, "all_copies", f"you chose to delete every copy of {group.keep.path.name}",
                    f"Every copy of {group.keep.path.name} goes to the bin: nothing of it stays in the places.",
                    copy.size_bytes, False)


def mark_choices(catalogue: Catalogue, mark_id: int) -> tuple[Mark, list[Proposal]]:
    """Everything a mark that is still proposed can be changed to: deleting the file, and every level and size of
    downgrade this file can be made into that saves space; what the mark is now is among them. Raises KeyError when
    there is no such mark."""
    marks = Marks(catalogue)
    mark = marks.get(mark_id)
    if mark.status != "proposed":
        raise MarkRefused(f"mark {mark_id} is {mark.status}; only a proposed mark can be changed")
    row = Inventory(catalogue).file_by_id(mark.file_id) if mark.file_id is not None else None
    if row is None or row.state not in ("active", "empty"):
        raise MarkRefused("its file is no longer in a scanned place")
    if row.sha256 != mark.sha256:
        raise MarkRefused("the file changed since it was marked; find proposals again")
    if mark.action == "compress":  # precise compression has one form: approved or declined, never changed
        return mark, [Proposal(mark.file_id, mark.path, mark.place_name, mark.sha256, mark.size_bytes, "compress",
                               None, None, None, None, mark.why, mark.reason, mark.effects, mark.freed_bytes,
                               mark.freed_estimated)]
    delete = _delete(catalogue, row, marks.open_marks(), mark.why)
    found = [] if isinstance(delete, str) else [delete]  # never deleting the only copy (N1.1)
    if row.state == "active":
        levels = [*((level, None) for level in REPLACING), *(("C", step) for step in STEPS)]
        for level, target in levels:
            proposal = _level(catalogue, row, level, target, mark.why, [mark.reason])
            if not isinstance(proposal, str) and proposal.freed_bytes > 0:
                # a copy changed to a downgrade still belongs to its duplicate group: the copy kept stays the same
                found.append(replace(proposal, keep_file_id=mark.keep_file_id, keep_path=mark.keep_path))
    return mark, found


def change_mark(catalogue: Catalogue, mark_id: int, action: str, level: str | None, target: int | None,
                by_whom: str, now: datetime) -> Mark:
    """The admin changes a mark that is still proposed to something else. Level C with no size given goes down to
    the first size below the file's. ffdrive leaves a changed mark alone when it proposes again."""
    with catalogue.transaction():
        mark, found = mark_choices(catalogue, mark_id)
        if action == "downgrade" and level == "C" and target is None:
            target = max((p.target for p in found if p.level == "C"), default=None)
        chosen = next((p for p in found if (p.action, p.level, p.target) == (action, level, target)), None)
        if chosen is None:
            raise MarkRefused(f"{mark.path.name} cannot be changed to {describe(action, level, target)}; it can be "
                              f"changed to {', '.join(describe(p.action, p.level, p.target) for p in found)}")
        return Marks(catalogue).change(mark, chosen, by_whom, now)


def _copy_proposal(copy: FileRow, group: DuplicateGroup, why: str, keep: FileRow | None = None) -> Proposal:
    keep = keep or group.keep
    same = (f"; the same content, only {', '.join(group.differs_in)} differ" if group.differs_in
            else "; the same content, stored differently" if group.match == "same content" else "")
    return Proposal(copy.id, copy.path, copy.place_name, copy.sha256, copy.size_bytes, "delete", None, None, keep.id,
                    keep.path, why, f"an exact copy of {keep.path.name} in {keep.place_name}{same}",
                    f"Nothing is lost: {keep.path} stays.", copy.size_bytes, False)


def _subclip_proposal(sub, why: str) -> Proposal:
    child, parent = sub.child_file, sub.parent_file
    window = span(sub.offset_s, sub.end_s)
    return Proposal(
        child.id,
        child.path,
        child.place_name,
        child.sha256,
        child.size_bytes,
        "delete",
        None,
        None,
        parent.id,
        parent.path,
        why,
        f"verified sub-clip ({clock(sub.child_duration_s)}) contained in {parent.path.name} at {window} "
        f"({sub.matched_share:.0%} verified; parent slides and transcript checked)",
        f"Nothing is lost: {parent.path} keeps the full recording and verified extraction at {window}.",
        child.size_bytes,
        False,
        keep_offset_s=sub.offset_s,
        keep_end_s=sub.end_s,
    )


def _delete(catalogue: Catalogue, row: FileRow, open_marks: dict[int, Mark], why: str) -> Proposal | str:
    """Deleting a file, or why it cannot be: an empty file loses nothing; a copy keeps another copy not marked for
    deletion; a verified sub-clip keeps its processed parent recording. The only copy of its content, or the last one
    not marked, is never deleted (N1.1)."""
    if row.state == "empty":
        return _empty_proposal(row, why)
    group = next((g for g in find_duplicates(catalogue) if any(c.id == row.id for c in g.copies)), None)
    others = [] if group is None else [c for c in group.copies if c.id != row.id
                                       and not (c.id in open_marks and open_marks[c.id].action == "delete")]
    if others:
        return _copy_proposal(row, group, why, keep=others[0])
    if content_kind(row.path) == "recording":
        from ffdrive.processing.subclips import list_subclips

        sub = next((s for s in list_subclips(catalogue) if s.child_file.id == row.id and s.ready_to_clean), None)
        if sub is not None and not (
            sub.parent_file.id in open_marks and open_marks[sub.parent_file.id].action == "delete"
        ):
            return _subclip_proposal(sub, why if why == "admin" else "subclip")
    return LAST_COPY if group else ONLY_COPY


def _empty_proposal(row: FileRow, why: str) -> Proposal:
    return Proposal(row.id, row.path, row.place_name, None, 0, "delete", None, None, None, None, why, "an empty file",
                    "Nothing is lost: the file is empty.", 0, False)


def _downgrade(catalogue: Catalogue, row: FileRow, now: datetime, unchanged_days: int,
               large_bytes: dict[str, int], leave_alone_from: float = LEAVE_ALONE_FROM) -> Proposal | None:
    """The downgrade a file should get, or None. Only files not changed for a long time, and large files of
    importance below `leave_alone_from`, are downgraded; a large file important enough, or whose importance is not
    worked out yet, is left alone. A recording is first shrunk one size (C); only if it cannot be, or that saves less
    than ENOUGH_SAVED of the file, is it replaced by its smaller version (A or B). A document is left alone. Large
    pictures and PDFs are shrunk one size (C)."""
    kind = content_kind(row.path)
    unchanged = row.modified_at is not None and now - row.modified_at >= timedelta(days=unchanged_days)
    large = (is_large(row.size_bytes, kind, large_bytes) and row.importance is not None
             and row.importance < leave_alone_from)
    reasons = ([f"not changed since {row.modified_at:%d %B %Y}"] if unchanged else []) + (
        [f"large: {size(row.size_bytes)}, and of low importance ({row.importance:.2f} of 1)"] if large else [])
    why = "large" if large else "unchanged"
    if kind == "recording" and reasons:
        shrink = _level(catalogue, row, "C", None, why, reasons)
        if not isinstance(shrink, str) and shrink.freed_bytes >= ENOUGH_SAVED * row.size_bytes:
            return shrink
        candidates = [(level, None) for level in REPLACING]  # the one its smaller version keeps
    elif kind in ("image", "pdf") and large:
        candidates = [("C", None)]
    else:  # a document is never replaced by its text and pictures alone: its pages would be lost (7.2, 11.3)
        return None
    for level, target in candidates:
        proposal = _level(catalogue, row, level, target, why, reasons)
        if not isinstance(proposal, str) and proposal.freed_bytes > 0:
            return proposal
    return None


def _level(catalogue: Catalogue, row: FileRow, level: str | None, target: int | None, why: str,
           reasons: list[str]) -> Proposal | str:
    """The proposal to downgrade a file to `level`, or why it cannot be done. Level C with no size given goes down to
    the first size below the file's. When the scan recorded `media_info`, that is used and the file is not read from
    disk again. The words for people never name the level; they say what it does."""
    kind = content_kind(row.path)
    reason = "; ".join(reasons)

    def proposal(effects: str, freed: int, estimated: bool, chosen: int | None = None) -> Proposal:
        return Proposal(row.id, row.path, row.place_name, row.sha256, row.size_bytes, "downgrade", level, chosen, None,
                        None, why, reason, effects, max(0, freed), estimated)

    if level in REPLACING:
        if kind != "recording":
            return f"only a recording can be changed to {describe('downgrade', level, None)}"
        package = checked_package(catalogue, row.content_id, row.sha256)
        if package is None:
            return "it needs to be processed first, with a package that passes its check"
        kept_level = package_level(package[0]) or "A"  # a package from before levels were kept is level A
        if kept_level != level:
            return f"its smaller version keeps {KEPT[kept_level]}; process it again to keep {KEPT[level]}"
        kept = "every sentence and every slide" if level == "A" else "every sentence, every slide and the speech as sound"
        gone = "The moving picture and the sound are" if level == "A" else "The moving picture is"
        return proposal(f"{gone} gone; {kept} stay, in {row.path.stem}{SUFFIX} next to where the file was.",
                        row.size_bytes - package[1], False)
    if level != "C":
        return f"there is no downgrade called {level}"
    if target is not None and target not in STEPS:
        return f"a smaller size is one of {', '.join(f'{step}p' for step in STEPS)}"
    info = row.media_info if (row.media_info or {}).get("v") == MEDIA_INFO_VERSION else None
    if info is not None and "unreadable" in info:
        return f"it cannot be read: {info['unreadable']}"
    try:
        if kind == "recording":
            if info is not None:
                height = int(info["height"]) if info.get("has_video") else None
            else:
                found = video_size(row.path)
                height = found.height if found is not None else None
            if height is None:
                return "it has only sound, so there is no picture to shrink"
            if not configured().shrink.can_shrink("recording", row.path.suffix):
                return f"ffdrive cannot shrink {row.path.suffix} recordings"
            chosen = target or step_below(height)
            if chosen is None or chosen >= height:
                return f"its picture is {height}p already"
            return proposal(f"The picture is scaled down from {height}p to {chosen}p; the sound, the length and "
                            "the subtitles stay.", _scaled(row.size_bytes, chosen, height), True, chosen)
        if kind == "image":
            shorter = (min(int(info["width"]), int(info["height"])) if info is not None
                       else min(picture_size(row.path)))
            chosen = target or step_below(shorter)
            if chosen is None or chosen >= shorter:
                return f"its shorter side is {shorter} pixels already"
            return proposal(f"The picture is scaled down from {shorter}p to {chosen}p on its shorter side; its format, "
                            "colours and EXIF stay.", _scaled(row.size_bytes, chosen, shorter), True, chosen)
        if kind == "pdf":
            pairs = ([(int(short_px), int(stored)) for short_px, stored in info.get("pictures", [])]
                     if info is not None
                     else [(min(w, h), stored) for _, w, h, stored in pdf_pictures(row.path)])
            largest = max((short_px for short_px, _ in pairs), default=0)
            chosen = target or step_below(largest)
            if chosen is None or chosen >= largest:
                return "no picture in it is larger than the size asked for"
            freed = sum(_scaled(stored, chosen, short_px) for short_px, stored in pairs if short_px > chosen)
            return proposal(f"Pictures larger than {chosen}p are scaled down; every page, its text and its drawings "
                            "stay.", freed, True, chosen)
    except (CannotDowngrade, UnreadableMediaError, OSError,
            pymupdf.FileDataError) as error:  # OSError: also a picture Pillow cannot read
        return f"it cannot be read: {getattr(error, 'reason', error)}"
    return f"only recordings, pictures and PDFs can be shrunk, not {kind} files"


def _scaled(size_bytes: int, target: int, current: int) -> int:
    """About how many bytes shrinking saves: the size is roughly in proportion to the number of pixels. Only an
    estimate: the real number is recorded once it is done."""
    return round(size_bytes * (1 - (target / current) ** 2))
