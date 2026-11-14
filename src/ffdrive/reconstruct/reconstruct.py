# Rebuilds a file that ffdrive's precise compression replaced by a flag file (NAME.ffpc), from the flag file and
# the store of the place it is in (.ffdrive-store). It needs Python 3 and, for a PDF, pikepdf; nothing of ffdrive
# and no database, so a copy of it sits in every store:
#     python3 .ffdrive-store/reconstruct.py "Reports/Q3 Review.docx.ffpc" [--out FOLDER]
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import sys
import zipfile
import zlib
from pathlib import Path

FORMAT = "ffpc-1"
SUFFIX = ".ffpc"
STORE = ".ffdrive-store"
MANIFEST = "manifest.json"


class RebuildError(Exception):
    """The file cannot be rebuilt: the flag file or a chunk it needs is missing or damaged."""


def find_store(flag: Path) -> Path:
    """The store of the place the flag file is in: the nearest .ffdrive-store in its folder or one above it."""
    for folder in Path(flag).resolve().parents:
        if (folder / STORE / "chunks").is_dir():
            return folder / STORE
    raise RebuildError(f"no {STORE} folder in or above {Path(flag).parent}")


def chunk_path(store: Path, sha256: str) -> Path:
    return store / "chunks" / sha256[:2] / sha256


def read_chunk(store: Path, sha256: str, size: int) -> bytes:
    """A shared unit from the store, checked against its SHA-256 and size."""
    path = chunk_path(store, sha256)
    if not path.is_file():
        raise RebuildError(f"the store has no chunk {sha256}")
    try:
        data = zlib.decompress(path.read_bytes())
    except zlib.error:
        raise RebuildError(f"the chunk {sha256} in the store is damaged") from None
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise RebuildError(f"the chunk {sha256} in the store is damaged")
    return data


def read_manifest(flag: Path) -> dict:
    with zipfile.ZipFile(flag) as archive:
        manifest = json.loads(archive.read(MANIFEST))
    if manifest.get("format") != FORMAT:
        raise RebuildError(f"{flag} is not a flag file this reconstructor reads ({manifest.get('format')})")
    return manifest


def store_pieces(manifest: dict) -> dict[str, int]:
    """The units a flag file takes from the store, by SHA-256, with their size."""
    if manifest["layout"] == "pdf":
        return {stream["sha256"]: stream["size"] for stream in manifest["streams"]}
    pieces = manifest["pieces"] if manifest["layout"] == "bytes" else \
        [piece for member in manifest["members"] for piece in member["pieces"]]
    return {piece["sha256"]: piece["size"] for piece in pieces if piece["in"] == "store"}


def rebuild(flag: Path, target: Path, store: Path | None = None) -> dict:
    """Write the original file to `target`, whole or not at all, after checking every piece it is made of.
    Returns the flag file's manifest."""
    flag = Path(flag)
    try:
        archive = zipfile.ZipFile(flag)
    except (OSError, zipfile.BadZipFile) as error:
        raise RebuildError(f"the flag file cannot be read: {error}") from None
    with archive:
        manifest = json.loads(archive.read(MANIFEST))
        if manifest.get("format") != FORMAT:
            raise RebuildError(f"{flag} is not a flag file this reconstructor reads ({manifest.get('format')})")
        store = store or find_store(flag)
        layout = manifest["layout"]
        if layout == "bytes":
            data = _joined(archive, store, manifest["pieces"])
            if hashlib.sha256(data).hexdigest() != manifest["sha256"]:
                raise RebuildError("the rebuilt file is not the original, byte for byte")
        elif layout == "zip":
            data = _zip(archive, store, manifest)
        elif layout == "pdf":
            data = _pdf(archive, store, manifest)
        else:
            raise RebuildError(f"unknown layout {layout}")
    target = Path(target)
    staged = target.with_name(f".{target.name}.{os.getpid()}.rebuilding")
    staged.write_bytes(data)
    os.replace(staged, target)
    return manifest


def _piece(archive: zipfile.ZipFile, store: Path, piece: dict) -> bytes:
    if piece["in"] == "store":
        return read_chunk(store, piece["sha256"], piece["size"])
    data = archive.read(piece["in"])
    if len(data) != piece["size"] or hashlib.sha256(data).hexdigest() != piece["sha256"]:
        raise RebuildError(f"the flag file's own part {piece['in']} is damaged")
    return data


def _joined(archive: zipfile.ZipFile, store: Path, pieces: list[dict]) -> bytes:
    return b"".join(_piece(archive, store, piece) for piece in pieces)


def _zip(archive: zipfile.ZipFile, store: Path, manifest: dict) -> bytes:
    """A zip package with every part as it was, in the same order and with the same names, times and settings;
    each part is checked against its SHA-256."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as package:
        for member in manifest["members"]:
            data = _joined(archive, store, member["pieces"])
            if hashlib.sha256(data).hexdigest() != member["sha256"]:
                raise RebuildError(f"the part {member['name']} rebuilt is not the original")
            info = zipfile.ZipInfo(member["name"], tuple(member["date_time"]))
            info.compress_type = member["compress_type"]
            info.external_attr = member["external_attr"]
            info.create_system = member["create_system"]
            info.extra = base64.b64decode(member["extra"])
            info.comment = base64.b64decode(member["comment"])
            package.writestr(info, data)
        package.comment = base64.b64decode(manifest["comment"])
    return out.getvalue()


def _pdf(archive: zipfile.ZipFile, store: Path, manifest: dict) -> bytes:
    """The PDF's skeleton with each stream taken out put back, as stored, under its own filters."""
    import pikepdf  # only PDFs need it

    wanted = {stream["sha256"]: stream["size"] for stream in manifest["streams"]}
    restored = set()
    with pikepdf.open(io.BytesIO(archive.read(manifest["skeleton"]))) as pdf:
        for obj in pdf.objects:
            if not isinstance(obj, pikepdf.Stream) or "/FFPCUnit" not in obj:
                continue
            sha = str(obj["/FFPCUnit"])
            if sha not in wanted:
                raise RebuildError(f"the skeleton names a stream the manifest does not: {sha}")
            raw = read_chunk(store, sha, wanted[sha])
            kept = {key: obj[aside] for key, aside in (("/Filter", "/FFPCFilter"), ("/DecodeParms", "/FFPCDecodeParms"))
                    if aside in obj}
            for key in ("/FFPCUnit", "/FFPCFilter", "/FFPCDecodeParms"):
                if key in obj:
                    del obj[key]
            obj.write(raw, filter=kept.get("/Filter"), decode_parms=kept.get("/DecodeParms"))
            if hashlib.sha256(obj.read_raw_bytes()).hexdigest() != sha:
                raise RebuildError(f"the stream {sha} did not go back as it was")
            restored.add(sha)
        if restored != set(wanted):
            raise RebuildError(f"the skeleton lacks {len(set(wanted) - restored)} of the streams it should hold")
        out = io.BytesIO()
        pdf.save(out, compress_streams=False, stream_decode_level=pikepdf.StreamDecodeLevel.none,
                 object_stream_mode=pikepdf.ObjectStreamMode.preserve)
    return out.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild a file that ffdrive replaced by a flag file (.ffpc).")
    parser.add_argument("flag", type=Path, help="the flag file, such as Report.docx.ffpc")
    parser.add_argument("--out", type=Path, help="the folder to write the file to (default: next to the flag file)")
    args = parser.parse_args(argv)
    manifest = read_manifest(args.flag)
    target = (args.out or args.flag.parent) / manifest["name"]
    if target.exists():
        print(f"{target} exists already; choose another folder with --out", file=sys.stderr)
        return 1
    try:
        rebuild(args.flag, target)
    except RebuildError as error:
        print(f"cannot rebuild {args.flag}: {error}", file=sys.stderr)
        return 1
    print(f"rebuilt {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
