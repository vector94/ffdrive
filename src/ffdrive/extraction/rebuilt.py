from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]
    import msvcrt  # type: ignore[import-not-found]
else:
    msvcrt = None  # type: ignore[assignment]

from ffdrive.core.probe import sha256_of
from ffdrive.cleanup import compressed as db
from ffdrive.core.catalogue import Catalogue
from ffdrive.reconstruct.reconstruct import RebuildError, rebuild
from ffdrive.storage.content import content_fingerprint

KEPT_IDLE_S = 3600  # a rebuilt copy is deleted an hour after it was last used
_CHECKED = ".checked"  # written next to a rebuilt copy once it passed the exact-duplicate test
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def rebuild_copy(catalogue: Catalogue, file_id: int, target: Path) -> Path:
    """Rebuild a compressed file at `target`, checked against the original's content fingerprint (and its bytes,
    for plain text, which the reconstructor checks). Raises RebuildError when it cannot be."""
    kept = db.compressed(catalogue, file_id)
    if kept is None:
        raise RebuildError("ffdrive has no flag file for it")
    if not os.access(kept.flag_path.parent, os.R_OK | os.X_OK):
        raise RebuildError(f"its folder cannot be opened: {kept.flag_path.parent}")
    if not kept.flag_path.is_file():
        raise RebuildError(f"its flag file is gone: {kept.flag_path.name}")
    rebuild(kept.flag_path, target)
    if kept.content_method is not None:
        after = content_fingerprint(target, sha256_of(target))
        if (after.method, after.sha256) != (kept.content_method, kept.content_sha256):
            target.unlink(missing_ok=True)
            raise RebuildError("the rebuilt file does not have the original's content")
    return target


def rebuilt_file(catalogue: Catalogue, file_id: int, sha256: str, name: str, data_dir: Path) -> Path:
    """A compressed file rebuilt for its preview and its download: data/work/rebuilt/<SHA-256>/<name>, made once and
    used again while it is kept, two requests never building it twice. Raises RebuildError."""
    folder = data_dir / "work" / "rebuilt" / sha256
    target = folder / name
    with _built_once(sha256, folder):
        if target.is_file() and (folder / _CHECKED).is_file():
            os.utime(target)  # used now: kept another hour
            return target
        staged = folder / f".{name}.building"
        try:
            rebuild_copy(catalogue, file_id, staged)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
        (folder / _CHECKED).touch()
    return target


def prune_rebuilt(data_dir: Path, max_bytes: int, now: float | None = None) -> int:
    """Delete the rebuilt copies unused for KEPT_IDLE_S, then, while they take more than `max_bytes`, the one
    unused the longest. Returns how many were deleted."""
    root = data_dir / "work" / "rebuilt"
    if not root.is_dir():
        return 0
    now = time.time() if now is None else now
    kept = []
    for folder in root.iterdir():
        if not folder.is_dir() or folder.name.startswith("."):  # the lock files sit beside the folders
            continue
        copies = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]
        used = max((p.stat().st_mtime for p in copies), default=0.0)
        kept.append((used, sum(p.stat().st_size for p in copies), folder))
    kept.sort()
    deleted, total = 0, sum(size for _, size, _ in kept)
    for used, size, folder in kept:
        if now - used > KEPT_IDLE_S or total > max_bytes:
            with _built_once(folder.name, folder):
                copies = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")] if folder.is_dir() else []
                fresh_used = max((p.stat().st_mtime for p in copies), default=0.0)
                if now - fresh_used <= KEPT_IDLE_S and total <= max_bytes:
                    continue
                shutil.rmtree(folder, ignore_errors=True)
            total -= size
            deleted += 1
    return deleted


def _lock_file(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return
    handle.seek(0)
    if handle.tell() == 0:
        handle.write("0")
        handle.flush()
    while True:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.05)


def _unlock_file(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


@contextmanager
def _built_once(sha256: str, folder: Path) -> Iterator[None]:
    """One build of a file at a time: a lock per SHA-256 in this process, and a lock file for the app's other
    processes. The second request waits for the first."""
    with _locks_guard:
        lock = _locks.setdefault(sha256, threading.Lock())
    with lock:
        folder.parent.mkdir(parents=True, exist_ok=True)
        with open(folder.parent / f".{sha256}.lock", "a+") as handle:
            _lock_file(handle)
            folder.mkdir(exist_ok=True)
            try:
                yield
            finally:
                _unlock_file(handle)
