"""What every way of shrinking must do, whichever it is: a smaller picture of the size asked for, a PDF that keeps its
pages and text, and a clear refusal for what it cannot shrink."""
import pymupdf
import pytest
from PIL import Image

from cleanup_helpers import pdf_with_picture, photo
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.shrink.interface import CannotDowngrade


@pytest.fixture(params=available("shrink"))
def shrink(request):
    return load("shrink", Settings({**DEFAULT_ENGINES, "shrink": request.param}, {}))


def test_todays_shrinking_is_there():
    assert DEFAULT_ENGINES["shrink"] in available("shrink")


def test_a_photo_shrinks_to_the_size_asked_for(shrink, tmp_path):
    big = photo(tmp_path / "photo.jpg", size=(2000, 1600))
    assert shrink.can_shrink("image", ".jpg")
    shrink.smaller("image", big, tmp_path / "work" / "photo.jpg", 720)
    with Image.open(tmp_path / "work" / "photo.jpg") as made:
        assert min(made.size) == 720
    assert (tmp_path / "work" / "photo.jpg").stat().st_size < big.stat().st_size


def test_a_pdf_keeps_its_pages_and_text(shrink, tmp_path):
    pdf = pdf_with_picture(tmp_path / "report.pdf", photo(tmp_path / "photo.jpg", size=(2000, 1600)))
    shrink.smaller("pdf", pdf, tmp_path / "work" / "report.pdf", 1440)
    with pymupdf.open(pdf) as before, pymupdf.open(tmp_path / "work" / "report.pdf") as after:
        assert before.page_count == after.page_count
        assert [page.get_text() for page in before] == [page.get_text() for page in after]


def test_what_it_cannot_shrink_is_refused_with_why(shrink, tmp_path):
    sound = tmp_path / "talk.flac"
    sound.write_bytes(b"fLaC")
    assert not shrink.can_shrink("recording", ".flac")
    with pytest.raises(CannotDowngrade) as refused:
        shrink.smaller("recording", sound, tmp_path / "work" / "talk.flac", 720)
    assert refused.value.reason
