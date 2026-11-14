from __future__ import annotations

import base64
import hashlib
import json
import zipfile
from pathlib import Path

from ffdrive.extraction.chapters import METHOD, MIN_SHARED, CannotSplit, Split, Unit
from ffdrive.extraction.pdf import skeleton
from ffdrive.reconstruct.reconstruct import FORMAT, MANIFEST, store_pieces


def stored_units(split: Split, shared: set[str]) -> list[Unit]:
    """The units of a split that go to the place's store: those shared, and large enough to be."""
    return [unit for unit in split.units if unit.sha256 in shared and unit.size >= MIN_SHARED]


def write_flag(path: Path, split: Split, shared: set[str], target: Path, original: dict) -> list[str]:
    """Write the flag file that stands for `path`: a zip of a manifest saying how to put the file back, and the
    parts of it that are not in the store (own/). `original` holds the original's sha256, size, content_method and
    content_sha256. Returns the SHA-256s of the units the flag file takes from the store, in order."""
    manifest = {"format": FORMAT, "made_by": f"ffdrive {METHOD}", "name": path.name, "layout": split.layout,
                **original}
    own: list[bytes] = []
    if split.layout == "bytes":
        data = path.read_bytes()
        manifest["pieces"] = _pieces(data, [(u.start, u.end, u.sha256) for u in split.units], shared, own)
    elif split.layout == "zip":
        manifest["members"], manifest["comment"] = _members(path, split, shared, own)
    else:
        bones, taken = skeleton(path, shared)
        own.append(bones)
        manifest["skeleton"] = "own/0"
        sizes = {unit.sha256: unit.size for unit in split.units}
        manifest["streams"] = [{"sha256": sha, "size": sizes[sha]} for sha in dict.fromkeys(taken)]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as flag:
        flag.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        for n, data in enumerate(own):
            flag.writestr(f"own/{n}", data)
    return list(store_pieces(manifest))


def _pieces(data: bytes, ranges: list[tuple[int, int, str]], shared: set[str], own: list[bytes]) -> list[dict]:
    """The ranges of `data` in order: each shared one taken from the store, the others joined into own parts."""
    pieces, pending = [], []

    def flush():
        if pending:
            joined = b"".join(pending)
            pieces.append({"in": f"own/{len(own)}", "sha256": hashlib.sha256(joined).hexdigest(), "size": len(joined)})
            own.append(joined)
            pending.clear()

    for start, end, sha in ranges:
        if sha in shared and end - start >= MIN_SHARED:
            flush()
            pieces.append({"in": "store", "sha256": sha, "size": end - start})
        else:
            pending.append(data[start:end])
    flush()
    return pieces


def _members(path: Path, split: Split, shared: set[str], own: list[bytes]) -> tuple[list[dict], str]:
    by_part: dict[str, list[Unit]] = {}
    for unit in split.units:
        by_part.setdefault(unit.part, []).append(unit)
    members = []
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            data = archive.read(info.filename)
            ranges = [(0, len(data), u.sha256) if u.kind == "part" else (u.start, u.end, u.sha256)
                      for u in by_part.get(info.filename, [])]
            if not ranges and data:
                ranges = [(0, len(data), hashlib.sha256(data).hexdigest())]
            members.append({"name": info.filename, "date_time": list(info.date_time),
                            "compress_type": info.compress_type, "external_attr": info.external_attr,
                            "create_system": info.create_system, "extra": base64.b64encode(info.extra).decode(),
                            "comment": base64.b64encode(info.comment).decode(),
                            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                            "pieces": _pieces(data, ranges, shared, own)})
        comment = base64.b64encode(archive.comment).decode()
    return members, comment


def unit_data(path: Path, units: list[Unit]) -> dict[str, bytes]:
    """These units' bytes, read from the file, by SHA-256; each checked against its SHA-256."""
    found: dict[str, bytes] = {}
    if any(unit.kind == "stream" for unit in units):
        import pikepdf  # only PDFs need it

        with pikepdf.open(path) as pdf:
            for unit in units:
                found[unit.sha256] = pdf.get_object(tuple(map(int, unit.part.split()))).read_raw_bytes()
    elif any(unit.part is not None for unit in units):
        with zipfile.ZipFile(path) as archive:
            for unit in units:
                data = archive.read(unit.part)
                found[unit.sha256] = data if unit.kind == "part" else data[unit.start:unit.end]
    else:
        data = path.read_bytes()
        found = {unit.sha256: data[unit.start:unit.end] for unit in units}
    for sha, data in found.items():
        if hashlib.sha256(data).hexdigest() != sha:
            raise CannotSplit(f"a part of {path.name} is not what its split recorded")
    return found
