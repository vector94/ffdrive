"""Generated sample files whose slide timings are known exactly.

They mirror the example in docs/requirements.md: a presentation (Roadmap.pdf), a copy
downloaded again (Roadmap (1).pdf), and a recording of a meeting where it was shown
(Kick off.mp4), plus a few variants for edge cases.
"""

from __future__ import annotations

import random
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw

VERSION = "2"  # bump to regenerate cached samples after changing this file

FRAME_W, FRAME_H = 1280, 720
PAGE_W, PAGE_H = 720, 540  # points, 4:3
RENDER_W = 960  # pixels; 960x720 on a 1280x720 frame leaves 160-pixel black bars
FPS = 10

PAGES = [
    ("Kickoff", "Welcome to the project kickoff"),
    ("Launch plan", "The launch moves to the second quarter"),
    ("Budget", "Quarter 1 budget is 120 thousand euro for the pilot team"),
    ("Budget", "Quarter 2 budget is 150 thousand euro for the pilot team"),
]
EXTRA_PAGE = ("Questions", "Thank you for listening")

# (label, start, end, narration)
SCHEDULE = [
    ("p1", 0.0, 10.0, "Welcome everyone to the project kickoff."),
    ("blank", 10.0, 14.0, ""),
    ("p2", 14.0, 24.0, "The launch moves to the second quarter."),
    ("p3", 24.0, 34.0, "For quarter one the budget is one hundred and twenty thousand euro."),
    ("p4", 34.0, 44.0, "For quarter two the budget grows to one hundred and fifty thousand euro."),
    ("p2", 44.0, 52.0, "Let us go back to the launch plan for a moment."),
    ("extra", 52.0, 60.0, "Thank you, any questions?"),
]

SUBTITLE_CUE = (15.0, 18.0, "The launch moves to the second quarter.")


@dataclass(frozen=True)
class ScheduleItem:
    label: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class SampleSet:
    pdf: Path
    pdf_copy: Path
    video: Path
    meeting: Path
    video_no_audio: Path
    audio_only: Path
    subtitled: Path
    broken: Path
    no_blank: Path  # the deck shown p1, p2, p3, p4, p2 with no blank screen in between
    faded: Path  # four slides of 10 s joined by 0.7 s fades, at 30 fps
    clicked_past: Path  # page 1 for 20 s, page 2 for only 1.5 s, page 3 for 10 s
    short_last: Path  # page 1 for 20 s, then page 4 for the last 2 s
    changes_only: Path  # the Kick off schedule with one frame per picture, as some screen recorders write
    schedule: list[ScheduleItem]


def _sample_set(dest: Path) -> SampleSet:
    return SampleSet(
        pdf=dest / "Roadmap.pdf",
        pdf_copy=dest / "Roadmap (1).pdf",
        video=dest / "Kick off.mp4",
        meeting=dest / "meeting.mp4",
        video_no_audio=dest / "no audio.mp4",
        audio_only=dest / "audio only.m4a",
        subtitled=dest / "subtitled.mp4",
        broken=dest / "broken.mp4",
        no_blank=dest / "no blank.mp4",
        faded=dest / "faded.mp4",
        clicked_past=dest / "clicked past.mp4",
        short_last=dest / "short last slide.mp4",
        changes_only=dest / "changes only.mp4",
        schedule=[ScheduleItem(label, start, end) for label, start, end, _ in SCHEDULE],
    )


def make_samples(dest: Path) -> SampleSet:
    """Create every sample file in `dest`, or reuse them if this version already made them."""
    dest.mkdir(parents=True, exist_ok=True)
    samples = _sample_set(dest)
    marker = dest / f".done-v{VERSION}"
    if marker.exists():
        return samples

    work = dest / "work"
    work.mkdir(exist_ok=True)

    _write_pdf(samples.pdf, PAGES)
    shutil.copyfile(samples.pdf, samples.pdf_copy)
    _write_pdf(work / "extra.pdf", [EXTRA_PAGE])

    frames = {f"p{i + 1}": _letterboxed_page(samples.pdf, i, work / f"p{i + 1}.png") for i in range(len(PAGES))}
    frames["extra"] = _letterboxed_page(work / "extra.pdf", 0, work / "extra.png")
    frames["blank"] = _blank_frame(work / "blank.png")

    segments = []
    for n, (label, start, end, narration) in enumerate(SCHEDULE):
        segments.append(_segment(frames[label], end - start, narration, work / f"seg{n}"))
    concat_list = work / "segments.txt"
    concat_list.write_text("".join(f"file '{s.as_posix()}'\n" for s in segments))
    _ffmpeg("-f", "concat", "-safe", "0", "-i", concat_list, "-c", "copy", samples.video)

    _ffmpeg("-i", samples.video, "-an", "-c:v", "copy", samples.video_no_audio)
    _ffmpeg("-i", samples.video, "-vn", "-c:a", "copy", samples.audio_only)

    srt = work / "subs.srt"
    start, end, text = SUBTITLE_CUE
    srt.write_text(f"1\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    _ffmpeg("-i", samples.video, "-i", srt, "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text",
            samples.subtitled)

    samples.broken.write_bytes(random.Random(0).randbytes(1024))

    # The webcam is a bright square that keeps moving, as a person on camera does. (Random noise is
    # no stand-in: the encoder turns it into a still texture that changes only at key frames.)
    _ffmpeg(
        "-i", samples.video,
        "-f", "lavfi", "-i", f"color=c=0x303030:s=240x180:r={FPS}",
        "-f", "lavfi", "-i", f"color=c=white:s=60x60:r={FPS}",
        "-filter_complex",
        "[1:v][2:v]overlay=x='90+80*sin(t*5)':y='60+50*cos(t*3.7)'[cam];"
        "[0:v]scale=960:540,pad=1280:720:40:100:color=0x202020,"
        "drawbox=x=0:y=0:w=1280:h=60:color=0x404040:t=fill[bg];"
        "[bg][cam]overlay=1010:510:shortest=1[v]",
        "-map", "[v]", "-map", "0:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy",
        samples.meeting,
    )

    _silent_talk(frames, [("p1", 10), ("p2", 10), ("p3", 10), ("p4", 10), ("p2", 8)], work / "nb", samples.no_blank)
    _silent_talk(frames, [("p1", 20), ("p2", 1.5), ("p3", 10)], work / "cp", samples.clicked_past)
    _silent_talk(frames, [("p1", 20), ("p4", 2)], work / "sl", samples.short_last)

    fades = []
    for i in range(len(PAGES)):
        fades += ["-loop", "1", "-framerate", "30", "-t", "10", "-i", frames[f"p{i + 1}"]]
    _ffmpeg(*fades, "-filter_complex",
            "[0][1]xfade=transition=fade:duration=0.7:offset=9.3[a];"
            "[a][2]xfade=transition=fade:duration=0.7:offset=18.6[b];"
            "[b][3]xfade=transition=fade:duration=0.7:offset=27.9,format=yuv420p[v]",
            "-map", "[v]", "-c:v", "libx264", "-r", "30", samples.faded)

    stills = work / "stills.txt"  # one frame per picture, each lasting until the next one
    last = SCHEDULE[-1][0]
    stills.write_text("".join(f"file '{frames[label].as_posix()}'\nduration {end - start}\n"
                              for label, start, end, _ in SCHEDULE) + f"file '{frames[last].as_posix()}'\n")
    _ffmpeg("-f", "concat", "-safe", "0", "-i", stills, "-fps_mode", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            samples.changes_only)

    shutil.rmtree(work)
    marker.write_text("ok\n")
    return samples


def _silent_talk(frames: dict[str, Path], shown: list[tuple[str, float]], stem: Path, out: Path) -> None:
    segments = [_segment(frames[label], duration, "", stem.with_name(f"{stem.name}{n}")) for n, (label, duration) in enumerate(shown)]
    listing = stem.with_suffix(".txt")
    listing.write_text("".join(f"file '{s.as_posix()}'\n" for s in segments))
    _ffmpeg("-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", out)


def _write_pdf(path: Path, pages: list[tuple[str, str]]) -> None:
    doc = pymupdf.open()
    for title, body in pages:
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        page.insert_text((30, 120), title, fontsize=40, fontname="helv")
        page.insert_text((30, 220), body, fontsize=24, fontname="helv")
    doc.save(path)
    doc.close()


def _letterboxed_page(pdf: Path, index: int, out: Path) -> Path:
    doc = pymupdf.open(pdf)
    zoom = RENDER_W / PAGE_W
    pix = doc[index].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    page_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()
    frame = Image.new("RGB", (FRAME_W, FRAME_H), "black")
    frame.paste(page_img, ((FRAME_W - page_img.width) // 2, (FRAME_H - page_img.height) // 2))
    frame.save(out)
    return out


def _blank_frame(out: Path) -> Path:
    frame = Image.new("RGB", (FRAME_W, FRAME_H), "black")
    ImageDraw.Draw(frame).text((20, FRAME_H - 30), "Connecting...", fill="white")
    frame.save(out)
    return out


def _segment(frame: Path, duration: float, narration: str, stem: Path) -> Path:
    out = stem.with_suffix(".mp4")
    if narration:
        speech = stem.with_suffix(".aiff")
        subprocess.run(["say", "-o", str(speech), narration], check=True)
        audio_input = ["-i", speech]
    else:
        audio_input = ["-f", "lavfi", "-t", str(duration), "-i", "anullsrc=r=44100:cl=mono"]
    _ffmpeg(
        "-loop", "1", "-framerate", str(FPS), "-t", str(duration), "-i", frame,
        *audio_input,
        "-filter_complex", f"[1:a]aresample=44100,apad,atrim=0:{duration}[a]",
        "-map", "0:v", "-map", "[a]",
        "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-ar", "44100", "-ac", "1", "-t", str(duration),
        out,
    )
    return out


def _srt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _ffmpeg(*args: object) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)
