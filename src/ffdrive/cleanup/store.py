from __future__ import annotations

import hashlib
import os
import shutil
import zlib
from pathlib import Path

from ffdrive.reconstruct import reconstruct
from ffdrive.reconstruct.reconstruct import STORE, chunk_path

README = """This folder is ffdrive's store for precise compression. Each file in chunks/ is a chapter, slide, page
or picture that several files of this place share, kept here once. A file ffdrive compressed is now a flag file,
NAME.ffpc, next to where the file was; ffdrive rebuilds it when someone opens it.

To rebuild one without ffdrive (Python 3, and pikepdf for a PDF):

    python3 .ffdrive-store/reconstruct.py "path/to/NAME.ffpc" --out SOME_FOLDER

Do not delete or change anything in this folder: the flag files need every chunk in it.
"""


def store_of(root: Path) -> Path:
    """The store of a place: a hidden folder at its root, which scans leave out."""
    return Path(root) / STORE


def prepare(store: Path) -> None:
    """Make the store, with the reconstructor and a note on how to use it; the reconstructor is replaced when
    ffdrive's copy changed."""
    (store / "chunks").mkdir(parents=True, exist_ok=True)
    source = Path(reconstruct.__file__)
    copy = store / "reconstruct.py"
    if not copy.is_file() or copy.read_bytes() != source.read_bytes():
        staged = store / f".reconstruct.py.{os.getpid()}.new"
        shutil.copyfile(source, staged)
        os.replace(staged, copy)
    note = store / "README.txt"
    if not note.is_file() or note.read_text(encoding="utf-8") != README:
        note.write_text(README, encoding="utf-8")


def put_chunk(store: Path, data: bytes) -> tuple[str, int]:
    """Keep a unit in the store once, compressed, and read it back to check it; a damaged copy there is replaced.
    Returns its SHA-256 and the bytes it takes in the store."""
    sha = hashlib.sha256(data).hexdigest()
    path = chunk_path(store, sha)
    if not path.is_file() or not chunk_ok(store, sha, len(data), thorough=True):  # missing, or damaged: written anew
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f".{sha}.{os.getpid()}.new")
        staged.write_bytes(zlib.compress(data, 9))
        os.replace(staged, path)
    reconstruct.read_chunk(store, sha, len(data))  # raises RebuildError when what is there is not this unit
    return sha, path.stat().st_size


def chunk_ok(store: Path, sha: str, size: int, thorough: bool) -> bool:
    """Whether a chunk is there: by its SHA-256 when thorough, else only that its file is there."""
    if not thorough:
        return chunk_path(store, sha).is_file()
    try:
        reconstruct.read_chunk(store, sha, size)
    except reconstruct.RebuildError:
        return False
    return True
