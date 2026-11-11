from slimstore.catalogue import Catalogue
from slimstore.pdfs import add_pdf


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
