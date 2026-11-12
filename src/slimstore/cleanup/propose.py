from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pymupdf

from slimstore.catalogue import Catalogue
from slimstore.cleanup.marks import Marks, Proposal
from slimstore.cleanup.media import (STEPS, VIDEO_ENCODERS, CannotDowngrade, pdf_pictures, picture_size, step_below,
                                     video_size)
from slimstore.duplicates import find_duplicates
from slimstore.inventory import Inventory
from slimstore.kinds import content_kind
from slimstore.models import DuplicateGroup, FileRow
from slimstore.package import package_sha256
from slimstore.readable import size

SLIMSTORE = "slimstore"  # 由 Slimstore 自己提出的标记，proposed_by 写这个
UNCHANGED_DAYS = 365  # 这么久没有改过的文件，看起来不再重要
LARGE_BYTES = {"recording": 200_000_000, "image": 5_000_000, "pdf": 20_000_000}  # 达到这个大小就算大文件
PROCESSING_STEPS = ("speech", "slides", "package")  # 录像的包通过检查时，这几步都已完成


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
    """这个内容通过检查的 .slim 包和它的大小，没有时给 None。检查：包是这个文件做的（manifest 里的 SHA-256 相同），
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
    """Slimstore 对扫描过的地点提出的每一件事：删除不保留的完全相同的副本和空文件，把大文件和很久没改的文件降级。
    只读文件，什么都不改（N1.5）。读不出来的文件从不提出（8.8）。`large_bytes` 是每类文件算作大文件的大小。"""
    proposals: list[Proposal] = []
    copies: set[int] = set()
    for group in find_duplicates(catalogue):
        for copy in group.copies[1:]:
            copies.add(copy.id)
            proposals.append(_copy_proposal(copy, group, "copy"))
    for row in Inventory(catalogue).files(("active", "empty")):
        if row.state == "empty":
            proposals.append(_empty_proposal(row, "empty"))
        elif row.id not in copies:
            downgrade = _downgrade(catalogue, row, now, unchanged_days, large_bytes)
            if downgrade is not None:
                proposals.append(downgrade)
    return proposals


def refresh_proposals(catalogue: Catalogue, now: datetime, unchanged_days: int = UNCHANGED_DAYS,
                      large_bytes: dict[str, int] = LARGE_BYTES) -> RefreshReport:
    """把 Slimstore 的提议换成最新的：新的加上，还成立的换上最新的数字，不再成立的撤回。管理员自己的标记、已经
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
            if existing is not None and (existing.status != "proposed" or existing.proposed_by != SLIMSTORE):
                continue
            if existing is not None and (existing.action, existing.level, existing.target) == (
                    proposal.action, proposal.level, proposal.target):
                marks.refresh(existing.id, proposal)
                updated += 1
                continue
            if existing is not None:
                marks.set_status(existing.id, "withdrawn", SLIMSTORE, {"replaced by": proposal.reason})
                withdrawn += 1
            marks.add(proposal, SLIMSTORE)
            added += 1
        for file_id, mark in open_marks.items():
            if mark.status == "proposed" and mark.proposed_by == SLIMSTORE and file_id not in wanted:
                marks.set_status(mark.id, "withdrawn", SLIMSTORE, {"reason": "no longer applies"})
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
    """管理员自己要做的一件事，先检查能不能做：唯一的一份从不删除，其余每一份都已经标记删除时也不删除（N1.1）；
    每个级别只给做得出来的文件；一个文件只有一个未结束的标记。"""
    row = file_at(catalogue, path)
    if row.state == "unreadable":
        raise MarkRefused(f"it cannot be read ({row.note}); the admin decides about it outside Slimstore")
    open_marks = Marks(catalogue).open_marks()
    if row.id in open_marks:
        raise MarkRefused(f"it already has a mark that is not finished: #{open_marks[row.id].id}")
    if action == "delete":
        if row.state == "empty":
            return _empty_proposal(row, "admin")
        group = next((g for g in find_duplicates(catalogue) if any(c.id == row.id for c in g.copies)), None)
        if group is None:
            raise MarkRefused("it is the only copy of its content, so it is never deleted")
        others = [c for c in group.copies if c.id != row.id
                  and not (c.id in open_marks and open_marks[c.id].action == "delete")]
        if not others:
            raise MarkRefused("every other copy is already marked for deletion")
        return _copy_proposal(row, group, "admin", keep=others[0])
    proposal = _level(catalogue, row, level, target, "admin", ["marked by the admin"])
    if isinstance(proposal, str):
        raise MarkRefused(proposal)
    return proposal


def _copy_proposal(copy: FileRow, group: DuplicateGroup, why: str, keep: FileRow | None = None) -> Proposal:
    keep = keep or group.keep
    same = (f"; the same content, only {', '.join(group.differs_in)} differ" if group.differs_in
            else "; the same content, stored differently" if group.match == "same content" else "")
    return Proposal(copy.id, copy.path, copy.place_name, copy.sha256, copy.size_bytes, "delete", None, None, keep.id,
                    keep.path, why, f"an exact copy of {keep.path.name} in {keep.place_name}{same}",
                    f"Nothing is lost: {keep.path} stays.", copy.size_bytes, False)


def _empty_proposal(row: FileRow, why: str) -> Proposal:
    return Proposal(row.id, row.path, row.place_name, None, 0, "delete", None, None, None, None, why, "an empty file",
                    "Nothing is lost: the file is empty.", 0, False)


def _downgrade(catalogue: Catalogue, row: FileRow, now: datetime, unchanged_days: int,
               large_bytes: dict[str, int]) -> Proposal | None:
    """一个文件该降到的级别，没有时给 None。很久没改、包通过检查的录像和文档降到 A 或 A'；大的录像、图片和 PDF
    降一级 B。"""
    kind = content_kind(row.path)
    unchanged = row.modified_at is not None and now - row.modified_at >= timedelta(days=unchanged_days)
    large = row.size_bytes >= large_bytes.get(kind, row.size_bytes + 1)
    reasons = ([f"not changed since {row.modified_at:%d %B %Y}"] if unchanged else []) + (
        [f"large: {size(row.size_bytes)}"] if large else [])
    if unchanged and kind in ("recording", "document"):
        proposal = _level(catalogue, row, "A" if kind == "recording" else "A'", None, "unchanged", reasons)
        if not isinstance(proposal, str) and proposal.freed_bytes > 0:
            return proposal
    if large and kind in ("recording", "image", "pdf"):
        proposal = _level(catalogue, row, "B", None, "large", reasons)
        if not isinstance(proposal, str) and proposal.freed_bytes > 0:
            return proposal
    return None


def _level(catalogue: Catalogue, row: FileRow, level: str | None, target: int | None, why: str,
           reasons: list[str]) -> Proposal | str:
    """把一个文件降到 `level` 的提议；做不出来时给原因。级别 B 没有给尺寸时，降到比它现在小的第一级。"""
    kind = content_kind(row.path)
    reason = "; ".join(reasons)

    def proposal(effects: str, freed: int, estimated: bool, chosen: int | None = None) -> Proposal:
        return Proposal(row.id, row.path, row.place_name, row.sha256, row.size_bytes, "downgrade", level, chosen, None,
                        None, why, reason, effects, max(0, freed), estimated)

    if level in ("A", "A'"):
        wanted = "recording" if level == "A" else "document"
        if kind != wanted:
            return f"level {level} is for {wanted}s"
        package = checked_package(catalogue, row.content_id, row.sha256)
        if package is None:
            return f"level {level} needs the file processed first, with a package that passes its check"
        kept = "every sentence and every slide" if level == "A" else "the text of every page and its pictures"
        gone = "The moving picture and the sound are" if level == "A" else "Styles, layout and fonts are"
        return proposal(f"{gone} gone; {kept} stay, in {row.path.stem}.slim next to where the file was.",
                        row.size_bytes - package[1], False)
    if level != "B":
        return f"there is no level {level}"
    if target is not None and target not in STEPS:
        return f"level B goes to one of {', '.join(map(str, STEPS))}"
    try:
        if kind == "recording":
            found = video_size(row.path)
            if found is None:
                return "it has only sound, so level B has nothing to make smaller"
            if row.path.suffix.lower() not in VIDEO_ENCODERS:
                return f"level B cannot write {row.path.suffix} recordings"
            chosen = target or step_below(found.height)
            if chosen is None or chosen >= found.height:
                return f"its picture is {found.height}p already"
            return proposal(f"The picture is scaled down from {found.height}p to {chosen}p; the sound, the length and "
                            "the subtitles stay.", _scaled(row.size_bytes, chosen, found.height), True, chosen)
        if kind == "image":
            shorter = min(picture_size(row.path))
            chosen = target or step_below(shorter)
            if chosen is None or chosen >= shorter:
                return f"its shorter side is {shorter} pixels already"
            return proposal(f"The picture is scaled down from {shorter}p to {chosen}p on its shorter side; its format, "
                            "colours and EXIF stay.", _scaled(row.size_bytes, chosen, shorter), True, chosen)
        if kind == "pdf":
            pictures = pdf_pictures(row.path)
            largest = max((min(w, h) for _, w, h, _ in pictures), default=0)
            chosen = target or step_below(largest)
            if chosen is None or chosen >= largest:
                return "no picture in it is larger than the size asked for"
            freed = sum(_scaled(stored, chosen, min(w, h)) for _, w, h, stored in pictures if min(w, h) > chosen)
            return proposal(f"Pictures larger than {chosen}p are scaled down; every page, its text and its drawings "
                            "stay.", freed, True, chosen)
    except (CannotDowngrade, OSError, pymupdf.FileDataError) as error:  # OSError: Pillow 读不出的图片也是
        return f"it cannot be read: {getattr(error, 'reason', error)}"
    return f"level B is for recordings, pictures and PDFs, not {kind} files"


def _scaled(size_bytes: int, target: int, current: int) -> int:
    """缩小以后大约省下的字节：大小大致和像素数成正比。只是估计，做出来以后记下真正的数字。"""
    return round(size_bytes * (1 - (target / current) ** 2))
