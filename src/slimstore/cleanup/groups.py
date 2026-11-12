from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from slimstore.catalogue import Catalogue
from slimstore.cleanup.marks import Mark, Marks


@dataclass(frozen=True)
class DuplicateProposals:
    """一组完全相同的文件：保留的那一份，和提出删除的其余几份。"""

    keep_path: Path
    keep_place: str | None  # 保留的那一份所在的地点；None：它已经不在扫描过的地点里
    size_bytes: int  # 一份的大小，几份里最大的那个
    files: int  # 保留的那一份加上提出删除的几份
    copies: list[Mark]  # 提出删除（或者管理员改成降级）的几份，按地点和路径排列
    freed_bytes: int


@dataclass(frozen=True)
class ProposalGroups:
    """清理页面上还在提议中的标记，分成三组，都直接从数据库里的标记读出来。"""

    duplicates: list[DuplicateProposals]  # 大的在前，一样大时份数多的在前
    downgrades: list[Mark]  # 文件大的在前
    empty: list[Mark]  # 按路径排列


def proposal_groups(catalogue: Catalogue) -> ProposalGroups:
    """把还在提议中的标记分组：副本的标记按保留的那一份分成重复组，降级的标记一组，删除空文件的标记一组。管理员改过
    的标记留在原来的组里。"""
    marks = Marks(catalogue)
    proposed = marks.all(("proposed",))
    kept = marks.kept_files({mark.keep_file_id for mark in proposed if mark.keep_file_id is not None})
    by_keep: dict[Path, list[Mark]] = {}
    downgrades: list[Mark] = []
    empty: list[Mark] = []
    for mark in proposed:
        if mark.why == "empty" or (mark.action == "delete" and mark.sha256 is None):
            empty.append(mark)
        elif mark.keep_path is not None:  # 一份副本，删除它或者管理员改成了降级：都还在它的重复组里
            by_keep.setdefault(mark.keep_path, []).append(mark)
        else:  # 降级，或者管理员把降级改成了删除唯一的一份
            downgrades.append(mark)

    duplicates = []
    for keep_path, copies in by_keep.items():
        keep_id = next((mark.keep_file_id for mark in copies if mark.keep_file_id is not None), None)
        keep_place, keep_bytes = kept.get(keep_id, (None, 0))
        duplicates.append(DuplicateProposals(
            keep_path=keep_path, keep_place=keep_place, size_bytes=max(keep_bytes, *(m.size_bytes for m in copies)),
            files=1 + len(copies), copies=sorted(copies, key=lambda m: (m.place_name, str(m.path))),
            freed_bytes=sum(mark.freed_bytes for mark in copies)))
    duplicates.sort(key=lambda group: (-group.size_bytes, -group.files, str(group.keep_path)))
    downgrades.sort(key=lambda mark: (-mark.size_bytes, str(mark.path)))
    empty.sort(key=lambda mark: str(mark.path))
    return ProposalGroups(duplicates=duplicates, downgrades=downgrades, empty=empty)
