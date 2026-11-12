from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pymupdf

from ffdrive.catalogue import Catalogue
from ffdrive.cleanup.marks import KEPT, REPLACING, Mark, Marks, Proposal, describe
from ffdrive.cleanup.media import (STEPS, VIDEO_ENCODERS, CannotDowngrade, pdf_pictures, picture_size, step_below,
                                     video_size)
from ffdrive.duplicates import find_duplicates
from ffdrive.inventory import Inventory
from ffdrive.kinds import content_kind
from ffdrive.large import LARGE_BYTES, MEDIA_INFO_VERSION, is_large
from ffdrive.models import DuplicateGroup, FileRow
from ffdrive.package import SUFFIX, package_level, package_sha256
from ffdrive.readable import size

FFDRIVE = "ffdrive"  # 由 ffdrive 自己提出的标记，proposed_by 写这个
UNCHANGED_DAYS = 365  # 这么久没有改过的文件，看起来不再重要
LEAVE_ALONE_FROM = 0.5  # 重要程度到这个数的大文件留着不动，低于它的提出降级
ENOUGH_SAVED = 0.25  # 录像缩小一级至少要省下文件的这么多，不然只留文字和幻灯片
PROCESSING_STEPS = ("speech", "slides", "package")  # 录像的包通过检查时，这几步都已完成
# N1.1: the tool never deletes the only copy of any information. An empty file holds none, so it may go.
ONLY_COPY = "it is the only copy of its content: ffdrive never deletes it"
LAST_COPY = "every other copy is already marked for deletion, so it is the last one: ffdrive never deletes it"


class MarkRefused(Exception):
    """管理员要做的标记不能做。`reason` 是给人看的原因。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class RefreshReport(NamedTuple):
    added: int
    updated: int
    withdrawn: int


def checked_package(catalogue: Catalogue, content_id: int | None, sha256: str | None) -> tuple[Path, int] | None:
    """这个内容通过检查的包和它的大小，没有时给 None。检查：包是这个文件做的（manifest 里的 SHA-256 相同），
    manifest 里提到的每张图片都在；录像的处理每一步都已完成（N1.6）。"""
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


def find_proposals(catalogue: Catalogue, now: datetime, unchanged_days: int = UNCHANGED_DAYS,
                   large_bytes: dict[str, int] = LARGE_BYTES) -> list[Proposal]:
    """ffdrive 对扫描过的地点提出的每一件事：删除不保留的完全相同的副本和空文件，把重要程度低的大文件和很久没改的
    文件降级。重复组里的每一份，包括保留的那一份，都只在重复组里处理，不提出降级。只读文件，什么都不改（N1.5）。
    读不出来的文件从不提出（8.8）。`large_bytes` 是每类文件算作大文件的大小。"""
    proposals: list[Proposal] = []
    grouped: set[int] = set()
    for group in find_duplicates(catalogue):
        grouped.update(copy.id for copy in group.copies)
        for copy in group.copies[1:]:
            proposals.append(_copy_proposal(copy, group, "copy"))
    for row in Inventory(catalogue).files(("active", "empty")):
        if row.state == "empty":
            proposals.append(_empty_proposal(row, "empty"))
        elif row.id not in grouped:
            downgrade = _downgrade(catalogue, row, now, unchanged_days, large_bytes)
            if downgrade is not None:
                proposals.append(downgrade)
    return proposals


def refresh_proposals(catalogue: Catalogue, now: datetime, unchanged_days: int = UNCHANGED_DAYS,
                      large_bytes: dict[str, int] = LARGE_BYTES) -> RefreshReport:
    """把 ffdrive 的提议换成最新的：新的加上，还成立的换上最新的数字，不再成立的撤回。管理员自己的标记、已经
    批准的标记和被拒绝过的事都不动。"""
    marks = Marks(catalogue)
    proposals = find_proposals(catalogue, now, unchanged_days, large_bytes)
    added = updated = withdrawn = 0
    with catalogue.transaction():
        open_marks = marks.open_marks()
        wanted: set[int] = set()
        for proposal in proposals:
            kept = open_marks.get(proposal.keep_file_id)
            if marks.declined(proposal) or (kept is not None and kept.action == "delete"):
                continue  # 拒绝过的事不再提出；保留的那一份自己被标记删除时，不提出删除这一份
            wanted.add(proposal.file_id)
            existing = open_marks.get(proposal.file_id)
            if existing is not None and (existing.status != "proposed" or existing.proposed_by != FFDRIVE
                                         or existing.changed_by is not None):
                continue  # 已经批准的、管理员自己的、管理员改过的标记都不动
            if existing is not None and (existing.action, existing.level, existing.target) == (
                    proposal.action, proposal.level, proposal.target):
                marks.refresh(existing.id, proposal)
                updated += 1
                continue
            if existing is not None:
                marks.set_status(existing.id, "withdrawn", FFDRIVE, {"replaced by": proposal.reason})
                withdrawn += 1
            marks.add(proposal, FFDRIVE)
            added += 1
        for file_id, mark in open_marks.items():
            if (mark.status == "proposed" and mark.proposed_by == FFDRIVE and mark.changed_by is None
                    and file_id not in wanted):
                marks.set_status(mark.id, "withdrawn", FFDRIVE, {"reason": "no longer applies"})
                withdrawn += 1
        for mark in marks.orphaned_proposals(FFDRIVE):
            marks.set_status(mark.id, "withdrawn", FFDRIVE, {"reason": "no longer applies"})
            withdrawn += 1
    return RefreshReport(added, updated, withdrawn)


def file_at(catalogue: Catalogue, path: Path) -> FileRow:
    """扫描过的地点里这个路径上的文件。"""
    wanted = Path(path).expanduser().resolve()
    row = next((r for r in Inventory(catalogue).files(("active", "empty", "unreadable")) if r.path == wanted), None)
    if row is None:
        raise MarkRefused(f"{wanted} is not a file found in a scanned place")
    return row


def admin_proposal(catalogue: Catalogue, path: Path, action: str, level: str | None, target: int | None,
                   now: datetime) -> Proposal:
    """管理员自己要做的一件事，先检查能不能做：每个级别只给做得出来的文件；一个文件只有一个未结束的标记。删除唯一的
    一份只有管理员自己可以选，影响里说清楚内容从此没有了（N1.1）。"""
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
    other copy kept. ffdrive never carries one out (N1.1); one can only exist if made before that rule."""
    return mark.action == "delete" and mark.keep_path is None and mark.sha256 is not None


def mark_choices(catalogue: Catalogue, mark_id: int) -> tuple[Mark, list[Proposal]]:
    """一个还在提议中的标记可以改成的每一件事：删除，以及这个文件做得出来、能省下空间的每个降级级别和尺寸；现在的这
    一件也在里面。标记不存在时抛出 KeyError。"""
    marks = Marks(catalogue)
    mark = marks.get(mark_id)
    if mark.status != "proposed":
        raise MarkRefused(f"mark {mark_id} is {mark.status}; only a proposed mark can be changed")
    row = Inventory(catalogue).file_by_id(mark.file_id) if mark.file_id is not None else None
    if row is None or row.state not in ("active", "empty"):
        raise MarkRefused("its file is no longer in a scanned place")
    if row.sha256 != mark.sha256:
        raise MarkRefused("the file changed since it was marked; find proposals again")
    delete = _delete(catalogue, row, marks.open_marks(), mark.why)
    found = [] if isinstance(delete, str) else [delete]  # never deleting the only copy (N1.1)
    if row.state == "active":
        levels = [*((level, None) for level in REPLACING), *(("C", step) for step in STEPS)]
        for level, target in levels:
            proposal = _level(catalogue, row, level, target, mark.why, [mark.reason])
            if not isinstance(proposal, str) and proposal.freed_bytes > 0:
                # 一份副本改成降级以后还属于它的重复组：保留的那一份不变
                found.append(replace(proposal, keep_file_id=mark.keep_file_id, keep_path=mark.keep_path))
    return mark, found


def change_mark(catalogue: Catalogue, mark_id: int, action: str, level: str | None, target: int | None,
                by_whom: str, now: datetime) -> Mark:
    """管理员把一个还在提议中的标记改成另一件事。级别 C 没有给尺寸时，降到比它现在小的第一级。改过的标记 ffdrive
    重新提议时不再动。"""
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


def _delete(catalogue: Catalogue, row: FileRow, open_marks: dict[int, Mark], why: str) -> Proposal | str:
    """Deleting a file, or why it cannot be: an empty file loses nothing; a copy keeps another copy not marked for
    deletion. The only copy of its content, or the last one not marked, is never deleted (N1.1)."""
    if row.state == "empty":
        return _empty_proposal(row, why)
    group = next((g for g in find_duplicates(catalogue) if any(c.id == row.id for c in g.copies)), None)
    others = [] if group is None else [c for c in group.copies if c.id != row.id
                                       and not (c.id in open_marks and open_marks[c.id].action == "delete")]
    if others:
        return _copy_proposal(row, group, why, keep=others[0])
    return LAST_COPY if group else ONLY_COPY


def _empty_proposal(row: FileRow, why: str) -> Proposal:
    return Proposal(row.id, row.path, row.place_name, None, 0, "delete", None, None, None, None, why, "an empty file",
                    "Nothing is lost: the file is empty.", 0, False)


def _downgrade(catalogue: Catalogue, row: FileRow, now: datetime, unchanged_days: int,
               large_bytes: dict[str, int]) -> Proposal | None:
    """一个文件该做的降级，没有时给 None。很久没改的和重要程度低于 LEAVE_ALONE_FROM 的大文件才降级；重要程度够高
    或者还没有算出来的大文件留着不动。录像先缩小一级（B）；缩小不了，或者省下的不到文件的 ENOUGH_SAVED，才只留文字和
    幻灯片（A）。文档只留文字和图片（A'）。大的图片和 PDF 缩小一级（B）。"""
    kind = content_kind(row.path)
    unchanged = row.modified_at is not None and now - row.modified_at >= timedelta(days=unchanged_days)
    large = (is_large(row.size_bytes, kind, large_bytes) and row.importance is not None
             and row.importance < LEAVE_ALONE_FROM)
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
    """把一个文件降到 `level` 的提议；做不出来时给原因。级别 C 没有给尺寸时，降到比它现在小的第一级。
    有扫描时记下的 `media_info` 就直接用，不再去磁盘上读文件。给人看的话里不说级别的名字，只说做什么。"""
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
            if row.path.suffix.lower() not in VIDEO_ENCODERS:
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
    except (CannotDowngrade, OSError, pymupdf.FileDataError) as error:  # OSError: Pillow 读不出的图片也是
        return f"it cannot be read: {getattr(error, 'reason', error)}"
    return f"only recordings, pictures and PDFs can be shrunk, not {kind} files"


def _scaled(size_bytes: int, target: int, current: int) -> int:
    """缩小以后大约省下的字节：大小大致和像素数成正比。只是估计，做出来以后记下真正的数字。"""
    return round(size_bytes * (1 - (target / current) ** 2))
