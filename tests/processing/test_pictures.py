from PIL import Image

from drawings import letterboxed_title_slide
from ffdrive.processing.pictures import save_thumbnail


def test_thumbnail_is_a_small_webp(tmp_path):
    p = save_thumbnail(letterboxed_title_slide(), tmp_path / "t" / "x.webp")
    im = Image.open(p)
    assert im.format == "WEBP" and im.size == (320, 180)
