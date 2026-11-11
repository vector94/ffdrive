import hashlib

import pytest

from slimstore.catalogue import Catalogue
import slimstore.pdfs as pdfs
from slimstore.pdfs import UnreadablePdfError, add_pdf


def test_one_slide_per_page(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert len(ids) == 4
    s = cat.get_slide(ids[1])
    assert s.page_number == 2 and s.image_path is None and s.use_count == 1
    assert "launch moves to the second quarter" in s.text.lower()


def test_adding_the_same_pdf_again_adds_nothing(samples, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert add_pdf(cat, samples.pdf) == ids


def test_a_renamed_copy_is_recognised(samples, tmp_path):   # Review Focus 5
    cat = Catalogue.open(tmp_path / "c.db"); ids = add_pdf(cat, samples.pdf)
    assert add_pdf(cat, samples.pdf_copy) == ids


def test_a_file_that_is_not_a_pdf_adds_nothing(tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    bad = tmp_path / "broken.pdf"; bad.write_bytes(b"not a pdf")
    with pytest.raises(UnreadablePdfError):
        add_pdf(cat, bad)
    assert cat.find_source_by_sha256(hashlib.sha256(b"not a pdf").hexdigest()) is None


def test_a_password_protected_pdf_cannot_be_opened_and_adds_nothing(locked_pdf, tmp_path):
    cat = Catalogue.open(tmp_path / "c.db")
    with pytest.raises(UnreadablePdfError, match="password"):
        add_pdf(cat, locked_pdf)
    assert cat.find_source_by_sha256(hashlib.sha256(locked_pdf.read_bytes()).hexdigest()) is None


def test_a_pdf_that_fails_partway_adds_nothing(samples, tmp_path, monkeypatch):
    cat = Catalogue.open(tmp_path / "c.db")
    real = pdfs.render_page
    def fail_on_page_3(page, width):
        if page.number == 2:
            raise RuntimeError("disk full")
        return real(page, width)
    monkeypatch.setattr(pdfs, "render_page", fail_on_page_3)
    with pytest.raises(RuntimeError):
        add_pdf(cat, samples.pdf)
    monkeypatch.undo()
    assert len(add_pdf(cat, samples.pdf)) == 4


def test_adding_a_pdf_reports_each_page(samples, tmp_path):
    seen = []
    add_pdf(Catalogue.open(tmp_path / "c.db"), samples.pdf, progress=seen.append)
    assert seen == [0.25, 0.5, 0.75, 1.0]
