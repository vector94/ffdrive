import subprocess
import sys
import zipfile

import pytest

from chaptered import chapters, converted, deck, html, markdown, pdf, pdf_with_pages, picture, prose
from ffdrive.cleanup.store import prepare, put_chunk, store_of
from ffdrive.core.probe import sha256_of
from ffdrive.extraction.chapters import MIN_SHARED, split
from ffdrive.extraction.flag import stored_units, write_flag
from ffdrive.reconstruct.reconstruct import RebuildError, chunk_path, rebuild
from ffdrive.storage.content import content_fingerprint

KINDS = ("md", "txt", "html", "docx", "odt", "pptx", "odp", "pdf")


@pytest.fixture(scope="module")
def pairs(tmp_path_factory):
    """For each kind, a file and its later version: most chapters the same, one changed, one added."""
    base = tmp_path_factory.mktemp("chaptered")
    work, place = base / "work", base / "place"
    work.mkdir()
    place.mkdir()
    old = chapters(["Scope", "Roles", "Tools", "Safety", "Checks", "Handover"], [1, 2, 3, 4, 5, 6])
    new = old[:3] + [("Safety", prose(40, 7000))] + old[4:] + [("Appendix", prose(41, 5000))]
    pics = [picture(work / f"picture {n}.png", n) for n in range(8)]
    found = {"md": (markdown(place / "Handbook 2023.md", old), markdown(place / "Handbook 2024.md", new))}
    log = prose(7, 120_000)
    (place / "Field Log.txt").write_text(log)
    (place / "Field Log copy.txt").write_text(log[:60_000] + prose(8, 2000) + log[60_000:-500] + "changed line\n")
    found["txt"] = (place / "Field Log.txt", place / "Field Log copy.txt")
    pages = {1: pics[0], 3: pics[1]}
    found["html"] = (html(place / "Guide v1.html", old, pages), html(place / "Guide v2.html", new, pages))
    for kind in ("docx", "odt"):
        target = "docx:MS Word 2007 XML" if kind == "docx" else "odt"
        found[kind] = tuple(converted(found["html"][n], target, place / f"Manual {year}.{kind}", work)
                            for n, year in ((0, 2023), (1, 2024)))
    slides_old = [(f"Slide {n}", pics[n]) for n in range(6)]
    slides_new = slides_old[:4] + [("Slide 4 changed", pics[6]), ("Slide 6", pics[7])]
    found["pptx"] = (deck(place / "Training 2023.pptx", slides_old), deck(place / "Training 2024.pptx", slides_new))
    found["odp"] = tuple(converted(found["pptx"][n], "odp", place / f"Training {year}.odp", work)
                         for n, year in ((0, 2023), (1, 2024)))
    first = pdf(place / "Briefing 2023.pdf", slides_old, [("Start", 1), ("Middle", 3), ("End", 5)])
    found["pdf"] = (first, pdf_with_pages(place / "Briefing 2024.pdf", first, [0, 1, 2, 3], slides_new[4:],
                                          [("Start", 1), ("Middle", 3), ("End", 5)]))
    return place, found


def _shared(a, b) -> set[str]:
    return {u.sha256 for u in a.units if u.size >= MIN_SHARED} & {u.sha256 for u in b.units}


@pytest.mark.parametrize("kind", KINDS)
def test_repeated_chapters_split_into_the_same_units(pairs, kind):
    _, found = pairs
    a, b = (split(path) for path in found[kind])
    shared = _shared(a, b)
    share = sum(u.packed for u in a.units if u.sha256 in shared) / found[kind][0].stat().st_size
    assert share > 0.4, (kind, share)
    if kind != "txt":  # plain text has no chapters, only chunks
        assert {c.sha256 for c in a.chapters} & {c.sha256 for c in b.chapters}, kind


@pytest.mark.parametrize("kind", KINDS)
def test_a_flag_file_and_the_store_rebuild_the_file_with_the_same_content(pairs, kind, tmp_path):
    place, found = pairs
    path, other = found[kind]
    whole, part = split(path), split(other)
    shared = _shared(whole, part)
    store = store_of(place)
    prepare(store)
    for unit in stored_units(whole, shared):
        put_chunk(store, _unit_bytes(path, unit))
    before = content_fingerprint(path, sha256_of(path))
    original = {"sha256": sha256_of(path), "size": path.stat().st_size, "content_method": before.method,
                "content_sha256": before.sha256}
    flag = tmp_path / (path.name + ".ffpc")
    taken = write_flag(path, whole, shared, flag, original)
    assert taken and flag.stat().st_size < path.stat().st_size * 0.7, (kind, flag.stat().st_size)
    out = tmp_path / path.name
    rebuild(flag, out, store)
    after = content_fingerprint(out, sha256_of(out))
    assert (after.method, after.sha256) == (before.method, before.sha256)
    if kind in ("md", "txt", "html"):
        assert out.read_bytes() == path.read_bytes()


def test_a_damaged_chunk_stops_the_rebuild_and_writes_nothing(pairs, tmp_path):
    place, found = pairs
    path, other = found["md"]
    whole = split(path)
    shared = _shared(whole, split(other))
    store = store_of(place)
    prepare(store)
    units = stored_units(whole, shared)
    for unit in units:
        put_chunk(store, _unit_bytes(path, unit))
    flag = tmp_path / "Handbook 2023.md.ffpc"
    write_flag(path, whole, shared, flag, {"sha256": sha256_of(path), "size": path.stat().st_size,
                                           "content_method": "bytes", "content_sha256": None})
    chunk = chunk_path(store, units[0].sha256)
    kept = chunk.read_bytes()
    chunk.write_bytes(b"not the chunk")
    with pytest.raises(RebuildError):
        rebuild(flag, tmp_path / "out.md", store)
    assert not (tmp_path / "out.md").exists()
    chunk.write_bytes(kept)


def test_the_store_rebuilds_a_file_without_ffdrive(pairs, tmp_path):
    place, found = pairs
    path, other = found["docx"]
    whole = split(path)
    shared = _shared(whole, split(other))
    store = store_of(place)
    prepare(store)
    for unit in stored_units(whole, shared):
        put_chunk(store, _unit_bytes(path, unit))
    flag = place / "Archive" / (path.name + ".ffpc")  # anywhere below the store's folder
    flag.parent.mkdir(exist_ok=True)
    write_flag(path, whole, shared, flag, {"sha256": sha256_of(path), "size": path.stat().st_size,
                                           "content_method": None, "content_sha256": None})
    out = tmp_path / "out"
    out.mkdir()
    done = subprocess.run([sys.executable, "-I", str(store / "reconstruct.py"), str(flag), "--out", str(out)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    with zipfile.ZipFile(path) as before, zipfile.ZipFile(out / path.name) as after:
        assert [(i.filename, before.read(i)) for i in before.infolist()] == \
            [(i.filename, after.read(i)) for i in after.infolist()]


def _unit_bytes(path, unit) -> bytes:
    """A unit's bytes, read again from the file as the clean-up run reads them."""
    if unit.kind == "stream":
        import pikepdf

        with pikepdf.open(path) as pdf_file:
            return pdf_file.get_object(tuple(map(int, unit.part.split()))).read_raw_bytes()
    if unit.part is None:
        return path.read_bytes()[unit.start:unit.end]
    with zipfile.ZipFile(path) as archive:
        data = archive.read(unit.part)
    return data if unit.kind == "part" else data[unit.start:unit.end]
