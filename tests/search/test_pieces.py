"""Pieces: what search finds and answers cite, built from the catalogue at the end of processing."""
import hashlib
import shutil

from conftest import place_with
from decks import REV_A, REV_B, REV_C, make_deck, make_pptx
from fakes import speaking
from ffdrive.storage.inventory import Inventory
from ffdrive.processing.library import delete_results
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.search.outbox import queue_contents
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.processing.recordings import process_recording
from ffdrive.processing.decks import add_pptx
from ffdrive.storage.scan import scan_place

TALK = [Sentence(15.0, 18.0, "The launch moves to the second quarter."), Sentence(53.0, 55.0, "Thank you, any questions?")]


def doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def waiting(cat):
    return cat.connection.execute("SELECT op, piece_id FROM outbox WHERE processed_at IS NULL ORDER BY id").fetchall()


def recording(cat, tmp_path, slides: list[tuple[str, float, float]], said: list[tuple[float, float, str]]):
    """A recording written straight into the catalogue: each slide shown from start to end, and what was said."""
    path = tmp_path / "Talk.mp4"
    path.write_bytes(b"not really a video")
    rec = cat.add_source("recording", path, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    ids = []
    for number, (text, start, end) in enumerate(slides):
        slide_id = cat.add_slide(rec, number, text)
        cat.add_span(rec, SlideSpan(slide_id, ScreenKind.SLIDE, start, end))
        ids.append((slide_id, start, end))
    cat.save_sentences(rec, [LinkedSentence(Sentence(s, e, text),
                                            next((i for i, a, b in ids if a <= s < b), None)) for s, e, text in said])
    rebuild_pieces(cat, rec)
    return rec


def test_a_document_gets_one_piece_per_page_without_its_footer(cat, tmp_path):
    content = doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio overview", "Power budget", "Cooling plan"],
                                 footer="Ericsson Internal | Page {n}"))
    pieces = cat.pieces_of(content)
    assert [p.page_number for p in pieces] == [1, 2, 3]
    assert [p.slide_text for p in pieces] == ["Radio overview", "Power budget", "Cooling plan"]



def test_a_line_on_two_of_three_slides_is_content_not_a_footer(cat, tmp_path):
    content = doc(cat, make_deck(tmp_path / "Radios.pdf", ["Radio overview", "Radio 4480 power figures",
                                                            "Radio 4490 power figures"]))
    pieces = cat.pieces_of(content)
    assert [p.slide_text for p in pieces] == ["Radio overview", "Radio 4480 power figures", "Radio 4490 power figures"]
    assert "4480" in pieces[1].exact_codes and "4490" in pieces[2].exact_codes

def test_a_deck_slides_piece_carries_its_speaker_notes(cat, tmp_path, no_libreoffice):
    deck = make_pptx(tmp_path / "Review.pptx", [("Radio 4490", ["Chip X9"], "Mention the thermal test"),
                                                  ("Thermal", ["Fan speed 40%"], "")])
    content = cat.get_slide(add_pptx(cat, deck, data_dir=tmp_path / "data")[0]).origin_source_id
    first, second = cat.pieces_of(content)
    assert first.slide_text.endswith("Speaker notes: Mention the thermal test")
    assert "Speaker notes" not in second.slide_text


def test_a_recording_gets_a_piece_for_each_section_of_the_viewer(cat, samples, tmp_path):
    add_pdf(cat, samples.pdf)
    process_recording(samples.video, catalogue=cat, data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                      engines=speaking(TALK))
    rec = cat.find_source_by_sha256(hashlib.sha256(samples.video.read_bytes()).hexdigest())
    pieces = cat.pieces_of(rec)
    assert [round(p.start_s) for p in pieces] == [0, 14, 24, 34, 44, 52]
    launch = pieces[1]
    assert launch.page_number == 2 and launch.slide_text.startswith("Launch plan")
    assert "The launch moves to the second quarter" in launch.spoken_text
    assert pieces[5].page_number is None and pieces[5].spoken_text == "Thank you, any questions?"


def test_a_long_stretch_on_one_slide_is_split_on_sentence_boundaries(cat, tmp_path):
    said = [(i * 10.0, i * 10.0 + 9.0, f"Sentence number {i}.") for i in range(40)]
    rec = recording(cat, tmp_path, [("Long slide", 0.0, 400.0)], said)
    pieces = cat.pieces_of(rec)
    assert len(pieces) == 3
    assert " ".join(p.spoken_text for p in pieces) == " ".join(text for _, _, text in said)
    assert all(p.spoken_text.startswith("Sentence number") and p.spoken_text.endswith(".") for p in pieces)
    assert all(p.slide_text == "Long slide" for p in pieces)


def test_codes_carry_forward_into_later_pieces_of_a_recording(cat, tmp_path):
    rec = recording(cat, tmp_path, [("Radio 4490", 0.0, 10.0), ("Power", 10.0, 20.0)],
                    [(12.0, 15.0, "This unit draws 115W on chip X9.")])
    first, second = cat.pieces_of(rec)
    assert "4490" in first.exact_codes
    assert "Earlier: 4490" in second.resolved_text.splitlines()[0]
    assert {"115w", "x9"} <= set(second.exact_codes)


def test_exact_codes_leave_out_page_numbers_and_keep_the_document_number(cat, tmp_path):
    content = doc(cat, make_deck(tmp_path / "1_155 19-FGC 101 0490 Rev B.pdf",
                                 ["Radio overview", "Power budget", "Cooling plan"],
                                 footer="Classification 2026 | Page 1{n}"))
    codes = [p.exact_codes for p in cat.pieces_of(content)]
    assert all(not {"2026", "11", "12", "13"} & set(c) for c in codes)
    assert all("1/155 19-fgc 101 0490" in c for c in codes)


def test_a_newer_revision_marks_changed_and_removed_pieces_superseded(cat, tmp_path):
    id_b = doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    id_c = doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    title_b, x9_b, legacy_b = cat.pieces_of(id_b)
    title_c, x10_c = cat.pieces_of(id_c)[0], cat.pieces_of(id_c)[2]
    assert (title_b.superseded_in, title_b.successor_id) == (id_c, title_c.id)  # unchanged: its copy in Rev C
    assert (x9_b.superseded_in, x9_b.successor_id) == (id_c, x10_c.id)
    assert (legacy_b.superseded_in, legacy_b.successor_id) == (id_c, None)
    assert all(p.superseded_in is None for p in cat.pieces_of(id_c))


def test_a_revision_only_scanned_in_between_still_marks_the_oldest(cat, tmp_path):
    id_a = doc(cat, make_deck(tmp_path / "Architecture Rev A.pdf", REV_A))
    scan_place(cat, place_with(tmp_path / "docs", make_deck(tmp_path / "Architecture Rev B.pdf", REV_B)), name="docs")
    id_c = doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    x8_a = cat.pieces_of(id_a)[1]
    assert (x8_a.superseded_in, x8_a.successor_id) == (id_c, cat.pieces_of(id_c)[2].id)


def test_three_processed_revisions_chain_their_successors(cat, tmp_path):
    id_a = doc(cat, make_deck(tmp_path / "Architecture Rev A.pdf", REV_A))
    id_b = doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    id_c = doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    x8_a, x9_b, x10_c = cat.pieces_of(id_a)[1], cat.pieces_of(id_b)[1], cat.pieces_of(id_c)[2]
    assert (x8_a.superseded_in, x8_a.successor_id) == (id_b, x9_b.id)
    assert (x9_b.superseded_in, x9_b.successor_id) == (id_c, x10_c.id)


def test_deleting_the_newer_revisions_results_clears_the_older_ones_marks(cat, tmp_path):
    id_b = doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    rev_c = make_deck(tmp_path / "Architecture Rev C.pdf", REV_C)
    scan_place(cat, place_with(tmp_path / "docs", rev_c), name="docs")  # its link stays after the delete
    id_c = doc(cat, rev_c)
    assert cat.pieces_of(id_b)[1].superseded_in == id_c
    delete_results(cat, id_c, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert [(p.superseded_in, p.successor_id) for p in cat.pieces_of(id_b)] == [(None, None)] * 3


def test_forgetting_the_place_that_linked_two_revisions_clears_their_marks(cat, tmp_path):
    older, newer = make_deck(tmp_path / "older.pdf", REV_B), make_deck(tmp_path / "newer.pdf", REV_C)
    id_b, id_c = doc(cat, older), doc(cat, newer)  # their names in the app link nothing
    folder = tmp_path / "docs"
    folder.mkdir()
    shutil.copy(older, folder / "Architecture Rev B.pdf")
    shutil.copy(newer, folder / "Architecture Rev C.pdf")
    scan_place(cat, folder, name="docs")
    assert cat.pieces_of(id_b)[1].superseded_in == id_c
    Inventory(cat).forget_place("docs")
    assert cat.pieces_of(id_b)[1].superseded_in is None


def test_deleting_results_deletes_pieces_and_queues_their_removal(cat, tmp_path):
    content = doc(cat, make_deck(tmp_path / "Notes.pdf", ["One idea", "Two ideas"]))
    ids = [p.id for p in cat.pieces_of(content)]
    delete_results(cat, content, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert cat.connection.execute("SELECT count(*) FROM pieces").fetchone()[0] == 0
    assert [row for row in waiting(cat) if row[0] == "delete_piece"] == [("delete_piece", i) for i in ids]


def test_processing_a_recording_again_from_the_start_removes_its_old_pieces_first(cat, tmp_path):
    rec = recording(cat, tmp_path, [("Radio 4490", 0.0, 10.0)], [(1.0, 4.0, "Hello.")])
    ids = [p.id for p in cat.pieces_of(rec)]
    cat.clear_recording_results(rec)
    assert cat.pieces_of(rec) == []
    assert [row for row in waiting(cat) if row[0] == "delete_piece"] == [("delete_piece", i) for i in ids]


def test_queueing_remembers_the_places_of_the_active_copies_even_without_pieces(cat, tmp_path):
    scan_place(cat, place_with(tmp_path / "hr", make_deck(tmp_path / "Pay scales.pdf", ["Pay scales"])), name="hr")
    content, hr = cat.connection.execute("SELECT content_id, place_id FROM files").fetchone()
    cat.connection.execute("UPDATE contents SET last_place_ids = NULL")
    assert queue_contents(cat, {content}) == 0  # no pieces yet: nothing for the index
    assert cat.connection.execute("SELECT last_place_ids FROM contents").fetchone()[0] == [hr]
    cat.connection.execute("DELETE FROM files")  # its place forgotten
    queue_contents(cat, {content})
    assert cat.connection.execute("SELECT last_place_ids FROM contents").fetchone()[0] == [hr]
