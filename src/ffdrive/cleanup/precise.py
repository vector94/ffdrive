from __future__ import annotations

import os
import shutil
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from ffdrive.cleanup.store import chunk_ok, prepare, put_chunk, store_of
from ffdrive.cleanup.rules import CleanupRules as Rules
from ffdrive.core.models import FileRow
from ffdrive.core.probe import sha256_of
from ffdrive.core.readable import size
from ffdrive.cleanup import compressed as db
from ffdrive.cleanup.marks import Mark, Marks, Proposal
from ffdrive.core.catalogue import Catalogue
from ffdrive.storage import chapters as db_chapters
from ffdrive.storage.inventory import Inventory
from ffdrive.engines.shrink.interface import CannotDowngrade
from ffdrive.extraction.chapters import METHOD, MIN_SHARED, CannotSplit, split, splittable
from ffdrive.extraction.flag import stored_units, unit_data, write_flag
from ffdrive.extraction.rebuilt import rebuild_copy
from ffdrive.reconstruct.reconstruct import (SUFFIX, RebuildError, chunk_path, find_store, read_manifest, rebuild,
                                             store_pieces)
from ffdrive.storage.content import content_fingerprint

MANIFEST_PIECE_BYTES = 150  # what each piece adds to a flag file's manifest, about
NAMED_KEPT = timedelta(days=1)  # a chunk a flag file on disk names, though no record does, is looked for again after


class PutBackRefused(ValueError):
    """A compressed file that cannot be put back now. Its message says why, for people."""


# --- proposals --------------------------------------------------------------------------------------------------------

def candidates(catalogue: Catalogue, rules: Rules, now: datetime, rows: list[FileRow],
               taken: set[int]) -> list[FileRow]:
    """The files precise compression may take, the last resort for what nothing else frees: active text or slide
    files not saved for rules.precise_after_days, whose importance is known and below the cut-off, with no other
    proposal (`taken`)."""
    since = now - timedelta(days=rules.precise_after_days)
    return [row for row in rows
            if row.state == "active" and row.id not in taken and row.content_id is not None and splittable(row.path)
            and row.modified_at is not None and row.modified_at <= since
            and row.importance is not None and row.importance < rules.leave_alone_from]


def split_contents(catalogue: Catalogue, rows: list[FileRow]) -> None:
    """Split each of these files' contents not split yet by this method, once per content; a file that changed
    since its last scan waits for the next scan."""
    by_content = {row.content_id: row for row in rows}
    for content_id in sorted(db_chapters.unsplit(catalogue, set(by_content), METHOD)):
        row = by_content[content_id]
        try:
            if sha256_of(row.path) != row.sha256:
                continue
            found = split(row.path)
        except (FileNotFoundError, PermissionError):
            continue
        except CannotSplit as refused:
            db_chapters.save_split(catalogue, content_id, METHOD, [], [], str(refused))
            continue
        db_chapters.save_split(catalogue, content_id, METHOD,
                               [(c.ordinal, c.kind, c.title, c.size, c.sha256) for c in found.chapters],
                               [(u.ordinal, u.chapter, u.kind, u.part, u.start, u.end, u.size, u.packed, u.sha256)
                                for u in found.units], None)


def proposals(catalogue: Catalogue, rules: Rules, rows: list[FileRow]) -> list[Proposal]:
    """Compress each candidate at least rules.precise_min_share of which repeats in other candidates of its place
    (or is in the place's store already), when that frees space. A unit repeats per place, as each place keeps its
    own store. The space freed is an estimate: it depends on which other files of the group are compressed."""
    split_contents(catalogue, rows)
    units = db_chapters.units_of(catalogue, {row.content_id for row in rows})
    chapters = db_chapters.chapters_of(catalogue, {row.content_id for row in rows})
    place_ids = Inventory(catalogue).place_ids()
    found = []
    by_place: dict[str, list[FileRow]] = defaultdict(list)
    for row in rows:
        by_place[row.place_name].append(row)
    for place, members in by_place.items():
        holders: dict[str, set[int]] = defaultdict(set)
        for row in members:
            for unit in units.get(row.content_id, []):
                if unit.size >= MIN_SHARED:
                    holders[unit.sha256].add(row.content_id)
        stored = db.stored_chunks(catalogue, place_ids[place])
        names = {row.content_id: row.path.name for row in members}
        for row in members:
            proposal = _proposal(row, units.get(row.content_id, []), chapters.get(row.content_id, []), holders,
                                 stored, names, rules)
            if proposal is not None:
                found.append(proposal)
    return found


def _proposal(row: FileRow, units: list, chapters: list, holders: dict[str, set[int]], stored: dict[str, int],
              names: dict[int, str], rules: Rules) -> Proposal | None:
    repeated = [u for u in units if u.size >= MIN_SHARED and (len(holders[u.sha256]) > 1 or u.sha256 in stored)]
    if not repeated:
        return None
    freed_in_file = sum(u.packed for u in repeated)
    if freed_in_file < rules.precise_min_share * row.size_bytes:
        return None
    store_share = sum(0 if sha in stored else size_ / len(holders[sha])
                      for sha, size_ in {u.sha256: u.packed for u in repeated}.items())
    freed = int(freed_in_file - store_share - MANIFEST_PIECE_BYTES * len(units))
    if freed <= 0:
        return None
    others = defaultdict(int)
    for unit in repeated:
        for content_id in holders[unit.sha256] - {row.content_id}:
            others[content_id] += unit.packed
    also = [names[content_id] for content_id, _ in sorted(others.items(), key=lambda pair: -pair[1])][:2]
    shared = {u.sha256 for u in repeated}
    whole = [c.title for c in chapters if c.kind != "parts"
             and (mine := [u for u in units if u.chapter == c.ordinal and u.size >= MIN_SHARED])
             and all(u.sha256 in shared for u in mine)]
    total = sum(1 for c in chapters if c.kind != "parts")
    share = f"{freed_in_file / row.size_bytes:.0%}"
    if whole:
        named = ", ".join(f"“{title}”" for title in whole[:3]) + (f" and {len(whole) - 3} more" if len(whole) > 3
                                                                 else "")
        reason = f"{len(whole)} of its {total} chapters repeat in other files of {row.place_name}: {named}"
    else:
        reason = f"{share} of it repeats in other files of {row.place_name}"
    if also:
        reason += f"; also in {' and '.join(also)}"
    effects = (f"It is replaced by {row.path.name}{SUFFIX}, and what repeats ({share} of it) is kept once in the "
               f"store of {row.place_name}; ffdrive rebuilds the whole file whenever someone opens it.")
    return Proposal(row.id, row.path, row.place_name, row.sha256, row.size_bytes, "compress", None, None, None, None,
                    "repeated", reason, effects, freed, True)


# --- carrying out -----------------------------------------------------------------------------------------------------

def compress(catalogue: Catalogue, mark: Mark, data_dir: Path, now: datetime) -> dict:
    """Replace an approved file by its flag file. Every check comes first (N1.6): the shared units go to the store and
    are read back, the flag file is written in the work folder, and the file rebuilt from it must pass the
    exact-duplicate test against the original. Only then does the flag file take the file's place, in the same
    transaction that records it. The caller has checked the file is still the one marked."""
    inventory = Inventory(catalogue)
    row = inventory.file_by_id(mark.file_id)
    path = mark.path
    flag_path = path.with_name(path.name + SUFFIX)
    if flag_path.exists():  # a run that stopped after putting the flag file in place, before deleting the file
        return finish_before(catalogue, mark, now)
    try:
        whole = split(path)
    except CannotSplit as refused:
        raise CannotDowngrade(f"it cannot be split: {refused}") from None
    place_id = inventory.place_ids()[mark.place_name]
    stored = db.stored_chunks(catalogue, place_id)
    shared = {u.sha256 for u in whole.units if u.size >= MIN_SHARED} & (set(stored) | _held_elsewhere(catalogue,
                                                                                                         mark, row))
    if not shared:
        raise CannotDowngrade("nothing it holds repeats any more in a file of its place that is compressed or "
                              "approved for it")
    store = store_of(Path(inventory.place_roots()[mark.place_name]))
    prepare(store)
    to_store = {unit.sha256: unit for unit in stored_units(whole, shared)}
    new_chunks = []
    try:
        for sha, data in unit_data(path, list(to_store.values())).items():
            _, stored_bytes = put_chunk(store, data)
            if sha not in stored:
                new_chunks.append((sha, len(data), stored_bytes))
    except (CannotSplit, RebuildError) as error:
        raise CannotDowngrade(f"its shared parts cannot be kept in the store: {error}") from None
    fingerprint = content_fingerprint(path, mark.sha256)
    original = {"sha256": mark.sha256, "size": mark.size_bytes, "content_method": fingerprint.method,
                "content_sha256": fingerprint.sha256}
    work = data_dir / "work" / "precise" / str(mark.id)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    staged = path.parent / f".{flag_path.name}.ffdrive-new"
    try:
        flag = work / flag_path.name
        taken = write_flag(path, whole, shared, flag, original)
        _check(flag, work / path.name, store, original)
        shutil.copyfile(flag, staged)
        if staged.stat().st_size != flag.stat().st_size:
            raise CannotDowngrade("the flag file could not be copied next to the file")
        with catalogue.transaction():
            for sha, size_, stored_bytes in new_chunks:
                db.add_chunk(catalogue, place_id, sha, size_, stored_bytes, now)
            db.add_compressed(catalogue, mark.file_id, flag_path, original, flag.stat().st_size, mark.id, now,
                              set(taken))
            inventory.set_compressed(mark.file_id, True)
            os.replace(staged, flag_path)
            path.unlink()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        staged.unlink(missing_ok=True)
    added = sum(stored_bytes for _, _, stored_bytes in new_chunks)
    flag_bytes = flag_path.stat().st_size
    return {"outcome": f"compressed: {flag_path.name} stands for it, {len(set(taken))} of its parts kept once in "
                       f"the store of {mark.place_name} ({size(added)} added there)",
            "freed_bytes": mark.size_bytes - flag_bytes - added}


def finish_before(catalogue: Catalogue, mark: Mark, now: datetime) -> dict:
    """Finish what a run that stopped had done: its flag file stands next to the file, or in its place, and rebuilds
    the file marked. The file, if still there, goes in the transaction that records it."""
    flag_path = mark.path.with_name(mark.path.name + SUFFIX)
    if not flag_path.is_file():
        raise CannotDowngrade("the file is no longer there, and no flag file stands for it")
    try:
        manifest = read_manifest(flag_path)
        store = find_store(flag_path)
    except (OSError, RebuildError, zipfile.BadZipFile, KeyError, ValueError) as error:
        raise CannotDowngrade(f"something is already called {flag_path.name}, and it cannot be read: {error}") \
            from None
    if manifest["sha256"] != mark.sha256:
        raise CannotDowngrade(f"something is already called {flag_path.name}, and it stands for another file")
    original = {key: manifest[key] for key in ("sha256", "size", "content_method", "content_sha256")}
    check = mark.path.with_name(f".{mark.path.name}.ffdrive-check")
    try:
        _check(flag_path, check, store, original)
    finally:
        check.unlink(missing_ok=True)
    if mark.path.exists() and sha256_of(mark.path) != mark.sha256:
        raise CannotDowngrade("the file changed since it was marked; its flag file stands for it as it was")
    inventory = Inventory(catalogue)
    place_id = inventory.place_ids()[mark.place_name]
    stored = db.stored_chunks(catalogue, place_id)
    taken = store_pieces(manifest)
    with catalogue.transaction():
        for sha, size_ in taken.items():
            if sha not in stored:
                db.add_chunk(catalogue, place_id, sha, size_, chunk_path(store, sha).stat().st_size, now)
        db.add_compressed(catalogue, mark.file_id, flag_path, original, flag_path.stat().st_size, mark.id, now,
                          set(taken))
        inventory.set_compressed(mark.file_id, True)
        mark.path.unlink(missing_ok=True)
    return {"outcome": f"compressed: {flag_path.name} stands for it; the run before stopped before recording it",
            "freed_bytes": mark.size_bytes - flag_path.stat().st_size}


def _held_elsewhere(catalogue: Catalogue, mark: Mark, row: FileRow) -> set[str]:
    """The units of other files of the place that are compressed, or approved to be: those this file may share."""
    inventory = Inventory(catalogue)
    place_id = inventory.place_ids()[mark.place_name]
    file_ids = {c.file_id for c in db.compressed_in(catalogue, place_id)}
    file_ids |= {m.file_id for m in Marks(catalogue).all(("approved",))
                 if m.action == "compress" and m.place_name == mark.place_name and m.id != mark.id}
    contents = {other.content_id for other in inventory.files_by_ids(file_ids).values()
                if other.content_id is not None and other.content_id != row.content_id}
    return {u.sha256 for units in db_chapters.units_of(catalogue, contents).values() for u in units
            if u.size >= MIN_SHARED}


def _check(flag: Path, out: Path, store: Path, original: dict) -> None:
    """The file rebuilt from the flag file must pass the exact-duplicate test against the original; plain text must
    be the same byte for byte, which the reconstructor checks itself."""
    try:
        rebuild(flag, out, store)
    except RebuildError as error:
        raise CannotDowngrade(f"the file cannot be rebuilt from its flag file: {error}") from None
    after = content_fingerprint(out, sha256_of(out))
    if (after.method, after.sha256) != (original["content_method"], original["content_sha256"]):
        raise CannotDowngrade("the file rebuilt from its flag file does not have the same content")


# --- putting back -----------------------------------------------------------------------------------------------------

def put_back(catalogue: Catalogue, file_id: int, by_whom: str, now: datetime) -> Path:
    """Rebuild a compressed file in its place and remove its flag file. Its chunks stay in the store until no flag
    file names them (prune_stores)."""
    kept = db.compressed(catalogue, file_id)
    if kept is None:
        raise PutBackRefused("it is not compressed")
    if kept.path.exists():
        raise PutBackRefused(f"something is already at {kept.path}")
    staged = kept.path.with_name(f".{kept.path.name}.ffdrive-back")
    try:
        rebuild_copy(catalogue, file_id, staged)
    except RebuildError as error:
        raise PutBackRefused(f"it cannot be rebuilt: {error}") from None
    try:
        with catalogue.transaction():
            db.remove_compressed(catalogue, file_id)
            Inventory(catalogue).set_compressed(file_id, False)
            if kept.mark_id is not None:
                Marks(catalogue).note(kept.mark_id, "put back", by_whom, {"path": str(kept.path)})
            os.replace(staged, kept.path)
            kept.flag_path.unlink()
    finally:
        staged.unlink(missing_ok=True)
    marks = Marks(catalogue)
    if marks.take_run_lock():  # never while a clean-up run compresses a file that may take these chunks
        try:
            prune_stores(catalogue, now)
        finally:
            marks.release_run_lock()
    return kept.path


def prune_stores(catalogue: Catalogue, now: datetime) -> int:
    """Delete the chunks no flag file names any more. The database says which may be unnamed; the flag files on disk
    decide, so a chunk a flag file still needs is never deleted: a place with a folder or a flag file that cannot be
    read keeps all its chunks this time. A chunk found named on disk is not looked for again for NAMED_KEPT. Run
    only under the clean-up run lock. Returns how many were deleted."""
    ids = Inventory(catalogue).place_ids()
    roots = {ids[name]: Path(root) for name, root in Inventory(catalogue).place_roots().items()}
    deleted = 0
    for place_id, shas in db.unnamed_chunks(catalogue, now - NAMED_KEPT).items():
        root = roots.get(place_id)
        if root is None or not root.is_dir():
            continue
        named = _named_on_disk(root)
        if named is None:
            continue
        db.named_on_disk(catalogue, place_id, shas & named, now)
        gone = shas - named
        store = store_of(root)
        for sha in gone:
            chunk_path(store, sha).unlink(missing_ok=True)
        db.drop_chunks(catalogue, place_id, gone)
        deleted += len(gone)
    return deleted


def _named_on_disk(root: Path) -> set[str] | None:
    """Every chunk the flag files under a place's folder take from its store; None when a folder or a flag file
    could not be read, so what it names is not known."""
    named: set[str] = set()
    errors: list[OSError] = []
    for folder, subfolders, names in os.walk(root, onerror=errors.append):
        subfolders[:] = [sub for sub in subfolders if sub != ".ffdrive-store"]
        for name in names:
            if name.endswith(SUFFIX):
                try:
                    manifest = read_manifest(Path(folder) / name)
                except (OSError, RebuildError, zipfile.BadZipFile, KeyError, ValueError):
                    return None
                named |= set(store_pieces(manifest))
    return None if errors else named


# --- checks -----------------------------------------------------------------------------------------------------------

def check_place(catalogue: Catalogue, place_id: int, thorough: bool) -> list[tuple[Path, str]]:
    """Whether each compressed file of a place can still be rebuilt: its flag file is there and so is every chunk it
    takes (thorough: each chunk read and checked against its SHA-256). Each problem is recorded on its file and
    returned."""
    problems = []
    checked: dict[tuple[Path, str], bool] = {}  # a chunk many files share is read once

    def ok(store: Path, sha: str, size_: int) -> bool:
        if (store, sha) not in checked:
            checked[(store, sha)] = chunk_ok(store, sha, size_, thorough)
        return checked[(store, sha)]

    for kept in db.compressed_in(catalogue, place_id):
        problem = None
        if not os.access(kept.flag_path.parent, os.R_OK | os.X_OK):
            problem = f"its folder cannot be opened: {kept.flag_path.parent}"
        elif not kept.flag_path.is_file():
            problem = f"its flag file is gone: {kept.flag_path.name}"
        else:
            try:
                manifest = read_manifest(kept.flag_path)
                store = find_store(kept.flag_path)
            except (OSError, RebuildError, zipfile.BadZipFile, KeyError, ValueError) as error:
                problem = f"its flag file cannot be read: {error}"
            else:
                missing = [sha for sha, size_ in store_pieces(manifest).items() if not ok(store, sha, size_)]
                if missing:
                    problem = f"{len(missing)} of the chunks it needs are missing or damaged in the store"
        if problem != kept.rebuild_problem:
            db.set_problem(catalogue, kept.file_id, problem)
        if problem:
            problems.append((kept.path, problem))
    return problems
