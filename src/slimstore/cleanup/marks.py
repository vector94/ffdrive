from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from psycopg.types.json import Jsonb

from slimstore.catalogue import Catalogue

OPEN = ("proposed", "approved")  # 还没有结束的标记；每个文件最多一个
LEVEL_NAMES = {"A": "level A (text and slides)", "A'": "level A' (text and pictures)", "B": "level B"}

_COLUMNS = ("id, file_id, path, place_name, sha256, size_bytes, action, level, target, keep_file_id, keep_path, why, "
            "reason, effects, freed_bytes, freed_estimated, status, proposed_by, proposed_at, approved_by, "
            "approved_at, due_at, finished_at, outcome")


@dataclass(frozen=True)
class Proposal:
    """对一个文件提出的一件事：删除它，或者把它降到某个级别。"""

    file_id: int
    path: Path
    place_name: str
    sha256: str | None
    size_bytes: int
    action: str  # delete 或 downgrade
    level: str | None  # A、A' 或 B；删除时为 None
    target: int | None  # 级别 B 降到的尺寸，比如 720
    keep_file_id: int | None  # 删除一份副本时保留的那一份
    keep_path: Path | None
    why: str  # copy、empty、large、unchanged 或 admin
    reason: str
    effects: str
    freed_bytes: int
    freed_estimated: bool


@dataclass(frozen=True)
class Mark:
    id: int
    file_id: int | None
    path: Path
    place_name: str
    sha256: str | None
    size_bytes: int
    action: str
    level: str | None
    target: int | None
    keep_file_id: int | None
    keep_path: Path | None
    why: str
    reason: str
    effects: str
    freed_bytes: int
    freed_estimated: bool
    status: str
    proposed_by: str
    proposed_at: datetime
    approved_by: str | None
    approved_at: datetime | None
    due_at: datetime | None
    finished_at: datetime | None
    outcome: str | None

    @property
    def what(self) -> str:
        """这件事用平常的话说：删除，或者降到哪个级别。"""
        if self.action == "delete":
            return "delete"
        return f"downgrade to {LEVEL_NAMES[self.level]}" + (f", {self.target}p" if self.target else "")


@dataclass(frozen=True)
class HistoryEntry:
    mark_id: int
    at: datetime
    event: str
    by_whom: str
    detail: dict


class Marks:
    """清理标记和它们的历史，存在 catalogue 的数据库里。清理的 SQL 都在这里。"""

    def __init__(self, catalogue: Catalogue):
        self._conn = catalogue.connection

    def add(self, proposal: Proposal, by_whom: str) -> Mark:
        row = self._conn.execute(
            f"INSERT INTO cleanup_marks (file_id, path, place_name, sha256, size_bytes, action, level, target, "
            f"keep_file_id, keep_path, why, reason, effects, freed_bytes, freed_estimated, status, proposed_by) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'proposed', %s) RETURNING {_COLUMNS}",
            (proposal.file_id, str(proposal.path), proposal.place_name, proposal.sha256, proposal.size_bytes,
             proposal.action, proposal.level, proposal.target, proposal.keep_file_id,
             str(proposal.keep_path) if proposal.keep_path else None, proposal.why, proposal.reason, proposal.effects,
             proposal.freed_bytes, proposal.freed_estimated, by_whom)).fetchone()
        mark = _mark(row)
        self.note(mark.id, "proposed", by_whom, {"what": mark.what, "reason": mark.reason})
        return mark

    def refresh(self, mark_id: int, proposal: Proposal) -> None:
        """一个还在提议中的标记换上最新的原因、影响和空间。"""
        self._conn.execute(
            "UPDATE cleanup_marks SET sha256 = %s, size_bytes = %s, keep_file_id = %s, keep_path = %s, reason = %s, "
            "effects = %s, freed_bytes = %s, freed_estimated = %s WHERE id = %s AND status = 'proposed'",
            (proposal.sha256, proposal.size_bytes, proposal.keep_file_id,
             str(proposal.keep_path) if proposal.keep_path else None, proposal.reason, proposal.effects,
             proposal.freed_bytes, proposal.freed_estimated, mark_id))

    def get(self, mark_id: int) -> Mark:
        row = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE id = %s", (mark_id,)).fetchone()
        if row is None:
            raise KeyError(mark_id)
        return _mark(row)

    def open_marks(self) -> dict[int, Mark]:
        """每个有未结束标记的文件，按文件 id。"""
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE status = ANY(%s) AND file_id IS NOT NULL",
                                  (list(OPEN),)).fetchall()
        return {mark.file_id: mark for mark in map(_mark, rows)}

    def all(self, statuses: tuple[str, ...] | None = None) -> list[Mark]:
        """标记，最新的在前；可以只要某几种状态的。"""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM cleanup_marks WHERE (%s::text[] IS NULL OR status = ANY(%s)) ORDER BY id DESC",
            (list(statuses) if statuses else None, list(statuses) if statuses else None)).fetchall()
        return [_mark(row) for row in rows]

    def declined(self, proposal: Proposal) -> bool:
        """管理员是否已经拒绝过同一个内容的同一件事；拒绝过的不再提出。"""
        return self._conn.execute(
            "SELECT 1 FROM cleanup_marks WHERE status = 'declined' AND path = %s AND sha256 IS NOT DISTINCT FROM %s "
            "AND action = %s AND level IS NOT DISTINCT FROM %s AND target IS NOT DISTINCT FROM %s LIMIT 1",
            (str(proposal.path), proposal.sha256, proposal.action, proposal.level, proposal.target)).fetchone() is not None

    def due(self, now: datetime) -> list[Mark]:
        """已经批准、到了日期的标记，日期早的在前。"""
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM cleanup_marks WHERE status = 'approved' AND due_at <= %s "
                                  "ORDER BY due_at, id", (now,)).fetchall()
        return [_mark(row) for row in rows]

    def set_status(self, mark_id: int, status: str, by_whom: str, detail: dict | None = None, **fields) -> None:
        """改变一个标记的状态，同时写进历史。`fields` 是同时要改的列，比如 due_at。"""
        names = ["status", *fields]
        self._conn.execute(f"UPDATE cleanup_marks SET {', '.join(f'{n} = %s' for n in names)} WHERE id = %s",
                           (status, *fields.values(), mark_id))
        self.note(mark_id, status, by_whom, detail or {})

    def note(self, mark_id: int, event: str, by_whom: str, detail: dict) -> None:
        self._conn.execute("INSERT INTO cleanup_history (mark_id, event, by_whom, detail) VALUES (%s, %s, %s, %s)",
                           (mark_id, event, by_whom, Jsonb(detail)))

    def history(self, mark_id: int) -> list[HistoryEntry]:
        rows = self._conn.execute("SELECT mark_id, at, event, by_whom, detail FROM cleanup_history WHERE mark_id = %s "
                                  "ORDER BY id", (mark_id,)).fetchall()
        return [HistoryEntry(*row) for row in rows]

    def take_run_lock(self) -> bool:
        """在这个连接上拿住执行清理的锁；另一个进程正在执行时给 False，不等待。"""
        return self._conn.execute("SELECT pg_try_advisory_lock(hashtext('slimstore-cleanup'))").fetchone()[0]

    def release_run_lock(self) -> None:
        self._conn.execute("SELECT pg_advisory_unlock(hashtext('slimstore-cleanup'))")


def _mark(row: tuple) -> Mark:
    values = list(row)
    values[2] = Path(values[2])
    values[10] = Path(values[10]) if values[10] else None
    return Mark(*values)
