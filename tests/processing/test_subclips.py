from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ffdrive.cleanup.bin import POINTER_SUFFIX, restore
from ffdrive.cleanup.carry import approve, run_due
from ffdrive.cleanup.marks import Marks
from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.processing.recordings import process_recording
from ffdrive.processing.subclips import list_subclips, refresh_subclips
from ffdrive.storage.scan import scan_place


def _ffmpeg(*args: object) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def test_reencoded_subclip_waits_for_parent_verification_then_auto_approves_with_timestamped_pointer(
    cat, samples, tmp_path
):
    team = tmp_path / "team"
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    team.mkdir()
    home.mkdir()

    parent = team / "Townhall_Full.mp4"
    shutil.copyfile(samples.video, parent)

    # Re-encode a 30s sub-clip from [14s, 44s] with Clipchamp-style transcode changes (30fps, 44.1kHz stereo).
    child = home / "Townhall_Highlight_30s.mp4"
    _ffmpeg(
        "-ss", "14", "-to", "44", "-i", parent,
        "-c:v", "libx264", "-preset", "ultrafast", "-r", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2",
        child,
    )

    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")

    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    subclips = refresh_subclips(cat)
    assert len(subclips) == 1
    rec = subclips[0]
    assert rec.child_file.path == child.resolve()
    assert rec.parent_file.path == parent.resolve()
    assert rec.offset_s == pytest.approx(14.0, abs=1.5)
    assert rec.end_s == pytest.approx(44.0, abs=1.5)
    assert rec.matched_share >= 0.95
    assert rec.quality_ok is True

    # Gate 3 hold: parent is not processed yet, so sub-clip MUST NOT be proposed for deletion or premature downgrade.
    assert rec.extraction_verified is False
    assert rec.ready_to_clean is False
    refresh_proposals(cat, now)
    assert [m for m in Marks(cat).all() if m.path == child.resolve()] == []

    # Process the parent recording; _remember refreshes sub-clips and verifies Gate 3 (slides + speech completeness).
    process_recording(parent, catalogue=cat, data_dir=data_dir, out_dir=out_dir, level="A")
    verified = list_subclips(cat)
    assert len(verified) == 1
    assert verified[0].extraction_verified is True
    assert verified[0].ready_to_clean is True

    # With auto_approve_subclips=True (default), refresh_proposals creates and auto-approves the sub-clip mark.
    refresh_proposals(cat, now)
    sub_marks = [m for m in Marks(cat).all() if m.path == child.resolve()]
    assert len(sub_marks) == 1
    sub_mark = sub_marks[0]
    assert sub_mark.why == "subclip"
    assert sub_mark.status == "approved"
    assert sub_mark.keep_path == parent.resolve()
    assert sub_mark.keep_offset_s == pytest.approx(14.0, abs=1.5)
    assert sub_mark.keep_end_s == pytest.approx(44.0, abs=1.5)

    # Gate 4: Carry out clean-up -> moves child to reversible bin and leaves #t=<offset_s> HTML pointer.
    original_bytes = child.read_bytes()
    due = now + timedelta(days=8)
    carried = run_due(cat, data_dir, due, "admin")
    done_sub = next(m for m in carried if m.id == sub_mark.id)
    assert done_sub.status == "done"
    assert not child.exists()

    pointer = Path(f"{child}{POINTER_SUFFIX}")
    assert pointer.exists()
    html = pointer.read_text(encoding="utf-8")
    assert "#t=" in html
    meta_match = re.search(r'<script type="application/json" id="ffdrive-pointer">(.*?)</script>', html, re.DOTALL)
    assert meta_match is not None
    meta = json.loads(meta_match.group(1))
    assert meta["offset_s"] == pytest.approx(14.0, abs=1.5)
    assert meta["end_s"] == pytest.approx(44.0, abs=1.5)

    # Reversible restore puts exact bytes back and removes the pointer.
    restored = restore(cat, [sub_mark.id], "admin", due + timedelta(hours=1))
    assert restored[0].status == "restored"
    assert child.exists() and child.read_bytes() == original_bytes
    assert not pointer.exists()


def test_batch_cleanup_where_parent_becomes_package_and_subclip_is_binned_together(cat, samples, tmp_path):
    team = tmp_path / "team"
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    team.mkdir()
    home.mkdir()

    parent = team / "Master_60s.mp4"
    shutil.copyfile(samples.video, parent)
    # Set mtime old enough so parent is also proposed as unchanged downgrade once packaged.
    old_ts = (datetime(2025, 1, 1, tzinfo=UTC)).timestamp()
    import os
    os.utime(parent, (old_ts, old_ts))

    child = home / "Clip_20s.mp4"
    _ffmpeg(
        "-ss", "24", "-to", "44", "-i", parent,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        child,
    )

    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    process_recording(parent, catalogue=cat, data_dir=data_dir, out_dir=out_dir, level="A")

    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    refresh_proposals(cat, now)
    all_marks = Marks(cat).all()
    parent_mark = next(m for m in all_marks if m.path == parent.resolve())
    child_mark = next(m for m in all_marks if m.path == child.resolve())
    assert parent_mark.action == "downgrade"
    assert child_mark.why == "subclip" and child_mark.status == "approved"

    approve(cat, [parent_mark.id], "admin", now, now)
    carried = run_due(cat, data_dir, now + timedelta(days=8), "admin")
    statuses = {m.id: m.status for m in carried}
    assert statuses[parent_mark.id] == "done"
    assert statuses[child_mark.id] == "done"


def test_clip_with_unique_intro_fails_gate_1_and_is_never_deleted(cat, samples, tmp_path):
    team = tmp_path / "team"
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    team.mkdir()
    home.mkdir()

    parent = team / "Parent.mp4"
    shutil.copyfile(samples.video, parent)

    # Create a 6s unique noisy/visual intro + 20s slice of parent.
    intro = tmp_path / "intro.mp4"
    cut = tmp_path / "cut.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=10:d=6",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100:duration=6",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        intro,
    )
    _ffmpeg(
        "-ss", "14", "-to", "34", "-i", parent,
        "-c:v", "libx264", "-preset", "ultrafast", "-r", "10", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "1",
        cut,
    )
    concat_txt = tmp_path / "concat.txt"
    concat_txt.write_text(f"file '{intro.as_posix()}'\nfile '{cut.as_posix()}'\n")
    hybrid = home / "Edited_With_Custom_Intro.mp4"
    _ffmpeg("-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", hybrid)

    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    process_recording(parent, catalogue=cat, data_dir=data_dir, out_dir=out_dir, level="A")

    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    subclips = refresh_subclips(cat)
    for r in subclips:
        assert r.ready_to_clean is False
        assert r.block_reason is not None
    refresh_proposals(cat, now)
    assert [m for m in Marks(cat).all() if m.path == hybrid.resolve() and m.action == "delete"] == []


def test_higher_resolution_subclip_fails_gate_2_against_lower_resolution_parent(cat, samples, tmp_path):
    team = tmp_path / "team"
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    team.mkdir()
    home.mkdir()

    # Low-resolution 360p parent, sharp 720p sub-clip -> Gate 2 must refuse deletion.
    parent_low = team / "Full_360p.mp4"
    _ffmpeg(
        "-i", samples.video, "-vf", "scale=640:360",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "copy",
        parent_low,
    )
    child_hd = home / "Sharp_720p_Cut.mp4"
    _ffmpeg(
        "-ss", "14", "-to", "44", "-i", samples.video,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
        child_hd,
    )

    scan_place(cat, team, name="Team site", kind="shared_site")
    scan_place(cat, home, name="Personal drive", kind="personal_drive")
    process_recording(parent_low, catalogue=cat, data_dir=data_dir, out_dir=out_dir, level="A")

    subclips = refresh_subclips(cat)
    assert len(subclips) == 1
    assert subclips[0].quality_ok is False
    assert subclips[0].ready_to_clean is False
    assert "higher video resolution" in (subclips[0].block_reason or "")

    refresh_proposals(cat, datetime(2026, 11, 13, 12, 0, tzinfo=UTC))
    assert [m for m in Marks(cat).all() if m.path == child_hd.resolve() and m.action == "delete"] == []
