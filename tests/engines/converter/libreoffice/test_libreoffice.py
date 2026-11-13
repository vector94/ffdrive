"""Today's converter, LibreOffice: found on every platform, stopped whole, and never reaching out for what a file links
to."""
import shutil

import pytest

from decks import SLIDES, make_pptx
from ffdrive.engines.converter.libreoffice import convert as libreoffice
from ffdrive.engines.converter.libreoffice.convert import find_soffice
from ffdrive.processing.decks import add_pptx
from office_files import CLICKED, LINKED, linked_deck, linked_docx, linked_odt, parts


# --- LibreOffice on every platform -------------------------------------------------------------------------------------

def test_libreoffice_is_found_by_its_linux_name_too(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/libreoffice" if name == "libreoffice" else None)
    assert find_soffice() == "/usr/bin/libreoffice"


def test_libreoffice_is_found_where_its_windows_installer_puts_it(monkeypatch):
    windows = r"C:\Program Files\LibreOffice\program\soffice.exe"
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: name if name == windows else None)
    assert find_soffice() == windows


def test_a_deck_is_copied_for_libreoffice_where_links_cannot_be_made(tmp_path, monkeypatch):
    deck = make_pptx(tmp_path / "Radio review.pptx", SLIDES)
    (tmp_path / "work").mkdir()

    def refused(self, target, target_is_directory=False):
        raise OSError("symbolic links need an administrator on Windows")

    monkeypatch.setattr(type(deck), "symlink_to", refused)
    placed = libreoffice._place_deck(deck, tmp_path / "work")
    assert placed.name == "deck.pptx" and not placed.is_symlink() and placed.read_bytes() == deck.read_bytes()


def test_libreoffice_is_stopped_with_everything_it_started_on_windows_too(monkeypatch):
    calls = []

    class Running:
        pid = 4242

        def wait(self):
            calls.append("waited")

    monkeypatch.delattr(libreoffice.os, "killpg", raising=False)  # as on Windows
    monkeypatch.setattr(libreoffice.subprocess, "run", lambda command, **kwargs: calls.append(command))
    libreoffice._stop(Running())
    assert calls == [["taskkill", "/F", "/T", "/PID", "4242"], "waited"]


@pytest.mark.parametrize("make", [linked_docx, linked_odt])
def test_an_office_file_is_converted_from_a_copy_whose_linked_pictures_point_nowhere(documents, tmp_path, make):
    original = make(documents, tmp_path / f"Linked{'.docx' if make is linked_docx else '.odt'}")
    before = original.read_bytes()
    work = tmp_path / "work"
    work.mkdir()
    converted = libreoffice.offline_input(original, work)
    assert converted.parent == work and original.read_bytes() == before  # the file itself is never changed (N1.5)
    assert LINKED.encode() in parts(original) and LINKED.encode() not in parts(converted)
    assert CLICKED.encode() in parts(converted)  # hyperlinks stay: nothing is fetched until clicked


def test_an_office_file_that_links_to_nothing_is_converted_as_it_is(documents, tmp_path):
    assert libreoffice.offline_input(documents.files[".xlsx"], tmp_path) == documents.files[".xlsx"]


def test_libreoffice_gets_a_copy_whose_links_to_load_point_nowhere(tmp_path):
    import zipfile

    deck = linked_deck(tmp_path / "linked.pptx", "http://127.0.0.1:9/pic.png")
    (tmp_path / "work").mkdir()
    placed = libreoffice._place_deck(deck, tmp_path / "work")
    with zipfile.ZipFile(placed) as copy:
        relations = copy.read("ppt/slides/_rels/slide1.xml.rels").decode()
        assert "127.0.0.1" not in relations  # the picture is not fetched
        assert "https://example.com/roadmap" in relations  # a hyperlink is never fetched while drawing: kept
        assert copy.read("ppt/slides/slide1.xml") == zipfile.ZipFile(deck).read("ppt/slides/slide1.xml")
    with zipfile.ZipFile(deck) as original:  # the deck itself is never changed
        assert "127.0.0.1" in original.read("ppt/slides/_rels/slide1.xml.rels").decode()


@pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")
def test_libreoffice_never_reaches_out_for_a_picture_linked_from_the_web(cat, tmp_path):
    import http.server
    import threading

    asked = []

    class Watch(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's name
            asked.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Watch)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        deck = linked_deck(tmp_path / "linked.pptx", f"http://127.0.0.1:{server.server_port}/pic.png")
        add_pptx(cat, deck, data_dir=tmp_path / "data")
    finally:
        server.shutdown()
    assert asked == []  # offline: drawing a deck never touches the network, whatever LibreOffice's version
