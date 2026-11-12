from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PIL import Image, ImageSequence

STEPS = (1440, 1080, 720, 480, 360)  # level C's sizes: a video's height, a picture's shorter side; 360 is the least
# Level C encodes a video again with the usual encoder for its container; the sound and the subtitles are copied as
# they are
VIDEO_ENCODERS = {".mp4": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".m4v": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".mov": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium", "-movflags", "+faststart"],
                  ".mkv": ["-c:v:0", "libx264", "-crf", "23", "-preset", "medium"],
                  ".webm": ["-c:v:0", "libvpx-vp9", "-crf", "33", "-b:v:0", "0"]}
JPEG_QUALITY = 90
PDF_JPEG_QUALITY = 85
DURATION_TOLERANCE_S = 0.5  # 重新编码以后，时长最多差这么多


class CannotDowngrade(Exception):
    """这个文件做不出所要的级别，或者做出来的结果没有通过检查。`reason` 是给人看的原因。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class VideoSize:
    width: int
    height: int
    duration_s: float
    audio_streams: int


def step_below(size: int) -> int | None:
    """The first of level C's sizes below this one; None when it is 360 or less already."""
    return next((step for step in STEPS if step < size), None)


def video_size(path: Path) -> VideoSize | None:
    """录像画面的宽和高、时长和声音流的个数；只有声音的录像给 None。"""
    found = _probe(path)
    pictures = [s for s in found["streams"] if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic")]
    if not pictures:
        return None
    audio = sum(1 for s in found["streams"] if s.get("codec_type") == "audio")
    return VideoSize(int(pictures[0]["width"]), int(pictures[0]["height"]), float(found["format"]["duration"]), audio)


def _probe(path: Path) -> dict:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise CannotDowngrade("ffprobe cannot read it as a recording")
    return json.loads(result.stdout)


def picture_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def pdf_pictures(path: Path) -> list[tuple[int, int, int, int]]:
    """PDF 里的每张图片：xref、像素宽、像素高、存储的字节数；同一张图片只列一次。"""
    found: dict[int, tuple[int, int, int, int]] = {}
    with pymupdf.open(path) as doc:
        for page in doc:
            for xref, _smask, width, height, *_ in page.get_images(full=True):
                if xref not in found:
                    found[xref] = (xref, width, height, len(doc.xref_stream_raw(xref)))
    return list(found.values())


def smaller_video(src: Path, dst: Path, target: int) -> None:
    """把录像的画面缩到 `target` 的高，宽按比例；声音和字幕照原样复制。做出来以后检查高、时长和声音流。"""
    encoder = VIDEO_ENCODERS.get(src.suffix.lower())
    if encoder is None:
        raise CannotDowngrade(f"ffdrive cannot shrink {src.suffix} recordings")
    before = video_size(src)
    if before is None:
        raise CannotDowngrade("it has no picture to make smaller")
    dst.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?", "-c", "copy",
         *encoder, "-vf", f"scale=-2:{target}", "-map_metadata", "0", str(dst)], capture_output=True, text=True)
    if result.returncode != 0:
        raise CannotDowngrade(f"ffmpeg could not make it smaller: {result.stderr.strip()[-300:]}")
    after = video_size(dst)
    if after is None or after.height != target or after.audio_streams != before.audio_streams \
            or abs(after.duration_s - before.duration_s) > DURATION_TOLERANCE_S:
        raise CannotDowngrade("the smaller recording did not keep its length and sound")


def smaller_picture(src: Path, dst: Path, target: int) -> None:
    """把图片缩到较短的一边为 `target`，每一帧都缩，格式、颜色配置和 EXIF 照旧。"""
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
    """把 PDF 里较短的一边大于 `target` 的图片缩到 `target`；照片仍是 JPEG，其余的是 PNG。文字、矢量图和页面不变：
    做出来以后检查页数和每一页的文字。"""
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


def place_package(package: Path, original: Path) -> Path:
    """把一个包复制到原文件所在的文件夹，以原文件命名，比如 Kick off.mp4 旁边的 Kick off.ffdrive；这个名字已经有
    别的东西时，名字后面加上序号。先复制成隐藏的文件夹，检查每个文件的大小，再改成正式的名字。"""
    from ffdrive.package import SUFFIX

    destination = original.parent / f"{original.stem}{SUFFIX}"
    number = 2
    while destination.exists():
        destination = original.parent / f"{original.stem} ({number}){SUFFIX}"
        number += 1
    building = original.parent / f".{destination.name}.ffdrive-new"
    if building.exists():
        shutil.rmtree(building)
    shutil.copytree(package, building)
    sizes = {p.relative_to(package): p.stat().st_size for p in package.rglob("*") if p.is_file()}
    copied = {p.relative_to(building): p.stat().st_size for p in building.rglob("*") if p.is_file()}
    if copied != sizes:
        shutil.rmtree(building)
        raise CannotDowngrade("the package could not be copied next to the file")
    building.rename(destination)
    return destination
