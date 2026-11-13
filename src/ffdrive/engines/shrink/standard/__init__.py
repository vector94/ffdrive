"""Today's shrinking: a recording's picture scaled down by ffmpeg, a picture by Pillow, the pictures in a PDF by
PyMuPDF. Each result is checked before clean-up uses it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pymupdf
from PIL import Image, ImageSequence

from ffdrive.core.probe import UnreadableMediaError, VideoSize, video_size
from ffdrive.engines.shrink.interface import CannotDowngrade, Shrinker

# Level C encodes a video again with the usual encoder for its container; the sound and the subtitles are copied as
# they are
VIDEO_ENCODERS = {".mp4": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".m4v": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".mov": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".mkv": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium"],
                  ".webm": ["-c:v:0", "libvpx-vp9", "-crf", "33", "-b:v:0", "0"]}
JPEG_QUALITY = 90
PDF_JPEG_QUALITY = 85
DURATION_TOLERANCE_S = 0.5  # after encoding again, the length may differ by this much at most


def create(options: dict) -> Shrinker:
    """Today's shrinking. It takes no options."""
    return StandardShrinker()


class StandardShrinker:
    def can_shrink(self, kind: str, suffix: str) -> bool:
        return kind in ("image", "pdf") or (kind == "recording" and suffix.lower() in VIDEO_ENCODERS)

    def smaller(self, kind: str, source: Path, dest: Path, target: int) -> None:
        make = {"recording": smaller_video, "image": smaller_picture, "pdf": smaller_pdf}.get(kind)
        if make is None:
            raise CannotDowngrade(f"only recordings, pictures and PDFs can be shrunk, not {kind} files")
        make(source, dest, target)


def _measured(path: Path) -> VideoSize | None:
    try:
        return video_size(path)
    except UnreadableMediaError as error:
        raise CannotDowngrade(error.reason) from None


def smaller_video(src: Path, dst: Path, target: int) -> None:
    """Scale a recording's picture down to a height of `target`, the width in proportion; the sound and the subtitles
    are copied as they are. What was made is then checked: its height, length and sound streams."""
    encoder = VIDEO_ENCODERS.get(src.suffix.lower())
    if encoder is None:
        raise CannotDowngrade(f"ffdrive cannot shrink {src.suffix} recordings")
    before = _measured(src)
    if before is None:
        raise CannotDowngrade("it has no picture to make smaller")
    dst.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-c", "copy",
         *encoder, "-vf", f"scale=-2:{target}", "-map_metadata", "0", str(dst)], capture_output=True, text=True)
    if result.returncode != 0:
        raise CannotDowngrade(f"ffmpeg could not make it smaller: {result.stderr.strip()[-300:]}")
    after = _measured(dst)
    if after is None or after.height != target or after.audio_streams != before.audio_streams \
            or abs(after.duration_s - before.duration_s) > DURATION_TOLERANCE_S:
        raise CannotDowngrade("the smaller recording did not keep its length and sound")


def smaller_picture(src: Path, dst: Path, target: int) -> None:
    """Scale a picture down so that its shorter side is `target`, every frame of it; its format, colour profile and
    EXIF stay as they were."""
    with Image.open(src) as image:
        width, height = image.size
        scale = target / min(width, height)
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        frames = [frame.copy().resize(size, Image.Resampling.LANCZOS) for frame in ImageSequence.Iterator(image)]
        options = {key: image.info[key] for key in ("exif", "icc_profile") if key in image.info}
        if image.format in ("JPEG", "WEBP"):
            options["quality"] = JPEG_QUALITY
        if image.format == "PNG":
            options["optimize"] = True
        if image.format == "TIFF" and "compression" in image.info:
            options["compression"] = image.info["compression"]
        if image.format == "GIF":
            options |= {key: image.info[key] for key in ("duration", "loop") if key in image.info}
        if len(frames) > 1:
            options |= {"save_all": True, "append_images": frames[1:]}
        dst.parent.mkdir(parents=True, exist_ok=True)
        frames[0].save(dst, format=image.format, **options)
    with Image.open(dst) as made:
        if min(made.size) != target:
            raise CannotDowngrade("the smaller picture does not have the size asked for")


def smaller_pdf(src: Path, dst: Path, target: int) -> None:
    """Scale the pictures in a PDF whose shorter side is larger than `target` down to `target`; photos stay JPEG, the
    others become PNG. The text, the drawings and the pages stay the same: the number of pages and each page's text
    are checked afterwards."""
    with pymupdf.open(src) as doc:
        done: set[int] = set()
        for page in doc:
            for xref, smask, width, height, *_ in page.get_images(full=True):
                if xref in done or min(width, height) <= target:
                    continue
                done.add(xref)
                picture = pymupdf.Pixmap(doc, xref)
                if picture.colorspace is not None and picture.colorspace.n == 4:
                    picture = pymupdf.Pixmap(pymupdf.csRGB, picture)
                if smask:
                    picture = pymupdf.Pixmap(picture, pymupdf.Pixmap(doc, smask))
                scale = target / min(width, height)
                small = pymupdf.Pixmap(picture, max(1, round(width * scale)), max(1, round(height * scale)), None)
                photo = doc.extract_image(xref)["ext"] in ("jpeg", "jpg", "jpx") and not small.alpha
                data = small.tobytes("jpeg", jpg_quality=PDF_JPEG_QUALITY) if photo else small.tobytes("png")
                page.replace_image(xref, stream=data)
        if not done:
            raise CannotDowngrade(f"no picture in it is larger than {target}p")
        dst.parent.mkdir(parents=True, exist_ok=True)
        doc.save(dst, garbage=4, deflate=True)
    with pymupdf.open(src) as before, pymupdf.open(dst) as after:
        if before.page_count != after.page_count or any(a.get_text() != b.get_text() for a, b in zip(before, after)):
            raise CannotDowngrade("the smaller PDF did not keep every page and its text")
