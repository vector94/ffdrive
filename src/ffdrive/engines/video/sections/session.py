"""Read a recording's packet times and frames through ffprobe and ffmpeg pipes.

Keeping media decoding in subprocesses avoids loading PyAV's libraries next to OpenCV's in the main process, aligns
every timestamp to the container's own clock so slides and speech stay in step, and catches truncated media streams.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import weakref

import cv2
import numpy as np

from ffdrive.core.probe import UnreadableMediaError

TIMELINE_FPS = 2.0
TIMELINE_STEP_S = 1.0 / TIMELINE_FPS
_PTS_RE = re.compile(r"\[Parsed_showinfo[^\n]*?pts_time:([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)")


def _display_rotation_deg(stream: dict) -> float:
    """Display rotation in degrees from stream tags or display-matrix side data."""
    tag_rot = (stream.get("tags") or {}).get("rotate")
    if tag_rot is not None:
        try:
            return float(tag_rot)
        except (TypeError, ValueError):
            pass
    for sd in stream.get("side_data_list") or ():
        if "rotation" in sd:
            try:
                return float(sd["rotation"])
            except (TypeError, ValueError):
                pass
    return 0.0


def _cleanup_timeline_file(fd: int, path: Path) -> None:
    try:
        os.close(fd)
    except OSError:
        pass
    path.unlink(missing_ok=True)


class TimelineFrames:
    """Disk-backed random-access `yuv420p` timeline store (`os.pread`, zero resident page-table bloat)."""

    def __init__(self, path: Path, n: int, th: int, tw: int):
        self.path = path
        self.n = max(1, int(n))
        self.th = int(th)
        self.tw = int(tw)
        self.shape = (self.n, self.th, self.tw)
        self.ndim = 3
        self._luma_bytes = self.tw * self.th
        self._record_bytes = (self.tw * self.th * 3) // 2
        self._fd = os.open(path, os.O_RDONLY)
        self._closed = False
        self._finalizer = weakref.finalize(self, _cleanup_timeline_file, self._fd, self.path)

    def __len__(self) -> int:
        return self.n

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._finalizer.detach()
            _cleanup_timeline_file(self._fd, self.path)

    def __enter__(self) -> TimelineFrames:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _norm_idx(self, idx: int) -> int:
        i = int(idx)
        if i < 0:
            i += self.n
        return max(0, min(self.n - 1, i))

    def _read_luma_one(self, idx: int) -> np.ndarray:
        i = self._norm_idx(idx)
        raw = os.pread(self._fd, self._luma_bytes, i * self._record_bytes)
        if len(raw) < self._luma_bytes:
            return np.zeros((self.th, self.tw), dtype=np.uint8)
        return np.frombuffer(raw, dtype=np.uint8).reshape((self.th, self.tw)).copy()

    def bgr(self, idx: int) -> np.ndarray:
        """Full 3-channel BGR frame at timeline index `idx`, decoded from planar `yuv420p`."""
        i = self._norm_idx(idx)
        raw = os.pread(self._fd, self._record_bytes, i * self._record_bytes)
        if len(raw) < self._record_bytes:
            return np.zeros((self.th, self.tw, 3), dtype=np.uint8)
        yuv = np.frombuffer(raw, dtype=np.uint8).reshape((self.th * 3 // 2, self.tw))
        return cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)

    def __getitem__(self, key) -> np.ndarray:
        if isinstance(key, (int, np.integer)):
            return self._read_luma_one(int(key))
        if isinstance(key, slice):
            start, stop, step = key.indices(self.n)
            indices = range(start, stop, step)
            out = np.empty((len(indices), self.th, self.tw), dtype=np.uint8)
            for out_i, src_i in enumerate(indices):
                out[out_i] = self._read_luma_one(src_i)
            return out
        if isinstance(key, tuple):
            first = self[key[0]]
            if len(key) <= 1:
                return first
            if isinstance(key[0], (int, np.integer)):
                return first[key[1:]]
            return first[(slice(None), *key[1:])]
        idxs = [int(k) for k in key]
        out = np.empty((len(idxs), self.th, self.tw), dtype=np.uint8)
        for out_i, src_i in enumerate(idxs):
            out[out_i] = self._read_luma_one(src_i)
        return out


class VideoSession:
    """Reads exact frames and short greyscale windows from a video stream at container-aligned elapsed times."""

    def __init__(self, video: Path):
        self.video = Path(video).resolve()
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(self.video)],
            capture_output=True, text=True,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            raise UnreadableMediaError(self.video, f"cannot open media container {self.video.name}: {probe.stderr.strip()}")
        try:
            meta = json.loads(probe.stdout)
        except ValueError as exc:
            raise UnreadableMediaError(self.video, f"cannot parse media metadata in {self.video.name}") from exc

        streams = [s for s in meta.get("streams", [])
                   if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic", 0)]
        if not streams:
            raise UnreadableMediaError(self.video, f"no video stream in {self.video.name}")

        vs = streams[0]
        self.stream_index = int(vs.get("index", 0))
        width = int(vs.get("width") or 0)
        height = int(vs.get("height") or 0)
        if width <= 0 or height <= 0:
            raise UnreadableMediaError(self.video, f"invalid video dimensions in {self.video.name}")
        if abs(round(_display_rotation_deg(vs))) % 180 == 90:
            width, height = height, width
        self.width, self.height = width, height

        fmt = meta.get("format") or {}
        raw_start = fmt.get("start_time") if fmt.get("start_time") is not None else vs.get("start_time")
        self._start_time = float(raw_start) if raw_start is not None else 0.0

        pkt_proc = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", str(self.stream_index),
             "-show_entries", "packet=pts_time,dts_time,flags", "-of", "csv=p=0", str(self.video)],
            capture_output=True, text=True,
        )
        pts_vals: list[float] = []
        kf_vals: list[float] = []
        for line in pkt_proc.stdout.splitlines():
            parts = line.strip().split(",")
            if not parts:
                continue
            t_str = parts[0] if parts[0] and parts[0] != "N/A" else (parts[1] if len(parts) > 1 else "")
            if not t_str or t_str == "N/A":
                continue
            try:
                t_val = max(0.0, float(t_str) - self._start_time)
            except ValueError:
                continue
            pts_vals.append(t_val)
            flags = parts[2] if len(parts) > 2 else (parts[-1] if len(parts) > 1 else "")
            if "K" in flags:
                kf_vals.append(t_val)

        if not pts_vals:
            raise UnreadableMediaError(self.video, f"corrupted or empty video stream in {self.video.name}")

        self.packet_pts = np.array(sorted(pts_vals), dtype=np.float64)
        self.keyframe_pts = np.array(sorted(kf_vals), dtype=np.float64) if kf_vals else np.array([0.0])

        dur_fmt = float(fmt.get("duration") or 0.0)
        dur_vs = float(vs.get("duration") or 0.0)
        max_pts = float(self.packet_pts[-1])
        self.stream_duration_s = max(dur_vs, max_pts, 0.04)
        self.duration_s = max(dur_fmt, self.stream_duration_s)

    def close(self) -> None:
        """No persistent file handles are held across calls; provided so callers can use `with VideoSession(...)`."""

    def __enter__(self) -> VideoSession:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def frame_at(self, t: float) -> np.ndarray | None:
        """The full-size BGR picture visible on screen at elapsed time `t` seconds."""
        t_clamped = max(0.0, min(self.duration_s, t))
        idx = int(np.searchsorted(self.packet_pts, t_clamped + 0.005, side="right")) - 1
        target_t = float(self.packet_pts[max(0, idx)])
        seek_s = max(0.0, target_t - 0.005)
        frame_bytes = self.width * self.height * 3

        out = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{seek_s:.3f}", "-i", str(self.video),
             "-map", f"0:{self.stream_index}", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            capture_output=True,
        ).stdout
        if len(out) < frame_bytes:
            # Near EOF on VFR or long-GOP streams: decode from the preceding keyframe with post-input seek
            kf_idx = max(0, int(np.searchsorted(self.keyframe_pts, target_t + 0.005, side="right")) - 1)
            kf_s = max(0.0, float(self.keyframe_pts[kf_idx]) - 0.01)
            post_s = max(0.0, target_t - kf_s - 0.005)
            out = subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{kf_s:.3f}", "-i", str(self.video),
                 "-ss", f"{post_s:.3f}", "-map", f"0:{self.stream_index}", "-frames:v", "1",
                 "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                capture_output=True,
            ).stdout
        if len(out) < frame_bytes:
            return None
        return np.frombuffer(out[:frame_bytes], dtype=np.uint8).reshape((self.height, self.width, 3)).copy()

    def gray_window(self, lo_s: float, hi_s: float, tw: int, th: int) -> tuple[np.ndarray, list[float]]:
        """Decode native frames in `[lo_s, hi_s]` scaled to `(tw, th)` greyscale with their exact elapsed PTS."""
        kf_idx = max(0, int(np.searchsorted(self.keyframe_pts, lo_s, side="right")) - 1)
        kf_s = float(self.keyframe_pts[kf_idx])
        if lo_s - kf_s <= 6.0:
            seek_s = max(0.0, kf_s - 0.01)
        else:
            i_pre = max(0, int(np.searchsorted(self.packet_pts, lo_s - 1e-3, side="left")) - 1)
            seek_s = max(0.0, float(self.packet_pts[i_pre]) - 0.01)
        dur_s = max(0.1, hi_s - seek_s + 0.05)

        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "info", "-copyts", "-ss", f"{seek_s:.3f}", "-t", f"{dur_s:.3f}",
             "-i", str(self.video), "-map", f"0:{self.stream_index}", "-an", "-sn", "-dn",
             "-fps_mode", "passthrough", "-vf", f"scale={tw}:{th},format=gray,showinfo", "-f", "rawvideo", "-"],
            capture_output=True,
        )
        frame_bytes = tw * th
        n = len(proc.stdout) // frame_bytes
        if n == 0:
            return np.zeros((0, th, tw), dtype=np.uint8), []
        raw_frames = np.frombuffer(proc.stdout[: n * frame_bytes], dtype=np.uint8).reshape((n, th, tw)).copy()
        pts_raw = [max(0.0, float(m.group(1)) - self._start_time)
                   for m in _PTS_RE.finditer(proc.stderr.decode("utf-8", "replace"))]
        if len(pts_raw) != n:
            pts_raw = [seek_s + k * (dur_s / max(1, n)) for k in range(n)]

        keep_idx: list[int] = []
        last_pre: int | None = None
        for idx, pt in enumerate(pts_raw):
            if pt < lo_s - 1e-3:
                last_pre = idx
            elif pt <= hi_s + 0.05:
                if not keep_idx and last_pre is not None:
                    keep_idx.append(last_pre)
                keep_idx.append(idx)
        if not keep_idx:
            return raw_frames[:1], pts_raw[:1]
        return raw_frames[keep_idx], [pts_raw[k] for k in keep_idx]


def _scaled_640_dims(orig_w: int, orig_h: int, max_dim: int = 640) -> tuple[int, int]:
    orig_w, orig_h = max(1, orig_w), max(1, orig_h)
    target = max(64, int(round(max_dim / 8)) * 8)
    if orig_w >= orig_h:
        tw = target
        th = max(64, int(round(orig_h * target / orig_w / 8)) * 8)
    else:
        th = target
        tw = max(64, int(round(orig_w * target / orig_h / 8)) * 8)
    return tw, th


def stream_timeline_640(video: Path, orig_w: int, orig_h: int, duration_s: float, work: Path,
                        fps: float = TIMELINE_FPS, *, max_dim: int = 640, stream_index: int = 0,
                        expected_video_s: float | None = None) -> TimelineFrames:
    """Stream `video` at `max_dim` `yuv420p` and `fps` directly to a temporary disk file (`O(1)` memory)."""
    tw, th = _scaled_640_dims(orig_w, orig_h, max_dim)
    cap_dur = max(0.05, float(duration_s))
    record_bytes = (tw * th * 3) // 2
    work.mkdir(parents=True, exist_ok=True)
    fd_out, tmp_name = tempfile.mkstemp(prefix="_sections_tl_", suffix=".yuv", dir=work)
    tmp_path = Path(tmp_name)

    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0", "-v", "error", "-i", str(Path(video).resolve()),
        "-t", f"{cap_dur:.3f}", "-map", f"0:{stream_index}", "-an", "-sn", "-dn",
        "-vf", f"fps={fps},scale={tw}:{th}", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-",
    ]
    total_written = 0
    try:
        with tempfile.TemporaryFile() as err_file:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)
            try:
                assert proc.stdout is not None
                while True:
                    chunk = proc.stdout.read(262144)
                    if not chunk:
                        break
                    os.write(fd_out, chunk)
                    total_written += len(chunk)
                ret = proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            err_file.seek(0)
            err_text = err_file.read(4096).decode("utf-8", "replace").strip()

        n = total_written // record_bytes
        if n == 0:
            if err_text:
                raise UnreadableMediaError(video, f"corrupted video stream in {video.name}: {err_text}")
            os.write(fd_out, bytes(record_bytes))
            n = 1
        min_stream_s = min(cap_dur, float(expected_video_s)) if expected_video_s is not None else cap_dur
        if (ret != 0 or err_text) and min_stream_s >= 4.0 and (n / fps) < 0.80 * min_stream_s:
            raise UnreadableMediaError(
                video, f"truncated or corrupted video stream in {video.name}: {err_text or f'exit {ret}'}"
            )
    except BaseException:
        try:
            os.close(fd_out)
        except OSError:
            pass
        tmp_path.unlink(missing_ok=True)
        raise

    os.close(fd_out)
    return TimelineFrames(tmp_path, n, th, tw)


def decode_timeline_640(video: Path, orig_w: int, orig_h: int, duration_s: float,
                        fps: float = TIMELINE_FPS, *, max_dim: int = 640, stream_index: int = 0,
                        expected_video_s: float | None = None) -> tuple[np.ndarray, int, int]:
    """Decode the recording at `max_dim` greyscale and `fps` into an in-memory `(N, th, tw)` array."""
    tw, th = _scaled_640_dims(orig_w, orig_h, max_dim)
    cap_dur = max(0.05, float(duration_s))
    expected_n = max(2, int(np.ceil(cap_dur * fps)) + 2)
    buf = np.empty((expected_n, th, tw), dtype=np.uint8)
    frame_bytes = tw * th

    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0", "-v", "error", "-i", str(Path(video).resolve()),
        "-t", f"{cap_dur:.3f}", "-map", f"0:{stream_index}", "-an", "-sn", "-dn",
        "-vf", f"fps={fps},scale={tw}:{th},format=gray", "-f", "rawvideo", "-",
    ]
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)
        try:
            assert proc.stdout is not None
            mv = memoryview(buf).cast("B")
            offset = 0
            limit = len(mv)
            while offset < limit:
                chunk = proc.stdout.read(min(65536, limit - offset))
                if not chunk:
                    break
                mv[offset : offset + len(chunk)] = chunk
                offset += len(chunk)
            while proc.stdout.read(65536):
                pass
            ret = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        err_file.seek(0)
        err_text = err_file.read(4096).decode("utf-8", "replace").strip()

    n = offset // frame_bytes
    if n == 0:
        if err_text:
            raise UnreadableMediaError(video, f"corrupted video stream in {video.name}: {err_text}")
        return np.zeros((1, th, tw), dtype=np.uint8), tw, th
    min_stream_s = min(cap_dur, float(expected_video_s)) if expected_video_s is not None else cap_dur
    if (ret != 0 or err_text) and min_stream_s >= 4.0 and (n / fps) < 0.80 * min_stream_s:
        raise UnreadableMediaError(
            video, f"truncated or corrupted video stream in {video.name}: {err_text or f'exit {ret}'}"
        )
    return buf[:n], tw, th


def bt_diff_pair(a_gray: np.ndarray, b_gray: np.ndarray) -> np.ndarray:
    """Symmetric 3x3 Birchfield-Tomasi `uint8` pixel dissimilarity, tolerant to subpixel jitter and codec ringing."""
    k3 = np.ones((3, 3), np.uint8)
    b_max = cv2.dilate(b_gray, k3)
    b_min = cv2.erode(b_gray, k3)
    a_max = cv2.dilate(a_gray, k3)
    a_min = cv2.erode(a_gray, k3)
    d_ab = cv2.max(cv2.subtract(a_gray, b_max), cv2.subtract(b_min, a_gray))
    d_ba = cv2.max(cv2.subtract(b_gray, a_max), cv2.subtract(a_min, b_gray))
    return cv2.max(d_ab, d_ba)


def cells_differ(a_gray: np.ndarray, b_gray: np.ndarray, mask_cells: np.ndarray, thresh: float,
                 px_delta: int = 24) -> bool:
    """Whether two 640px greyscale frames differ outside `mask_cells`."""
    gh, gw = mask_cells.shape
    diff = bt_diff_pair(a_gray[: gh * 8, : gw * 8], b_gray[: gh * 8, : gw * 8])
    cells = diff.reshape(gh, 8, gw, 8).transpose(0, 2, 1, 3).reshape(gh, gw, 64)
    top4 = np.partition(cells, -4, axis=-1)[..., -4:].mean(axis=-1)
    if bool(((top4 >= thresh) & (~mask_cells)).any()):
        return True
    pix_mask = cv2.resize(mask_cells.astype(np.uint8), (gw * 8, gh * 8), interpolation=cv2.INTER_NEAREST) > 0
    unmasked_diff = np.where(pix_mask, 0, diff)
    sparse_px = int((unmasked_diff > px_delta).sum())
    peak_px = int(unmasked_diff.max()) if unmasked_diff.size else 0
    return sparse_px >= 4 and peak_px >= px_delta + 14


def refine_boundary_pts(session: VideoSession, coarse_s: float, mask_cells: np.ndarray, tw: int, th: int,
                        thresh: float, *, direction: str = "enter", px_delta: int = 32,
                        max_end_s: float | None = None, step_s: float = TIMELINE_STEP_S) -> float:
    """Resolve a coarse timeline step to the exact native packet PTS where the picture changed."""
    upper_s = min(session.duration_s, max_end_s) if max_end_s is not None else session.duration_s
    if coarse_s <= 0.05 or coarse_s >= upper_s - 0.05:
        return round(min(upper_s, max(0.0, coarse_s)), 3)
    lo_s = max(0.0, coarse_s - max(0.75, 1.5 * step_s))
    hi_s = min(upper_s, coarse_s + max(0.55, 1.1 * step_s))

    i0 = int(np.searchsorted(session.packet_pts, lo_s, side="left"))
    i1 = int(np.searchsorted(session.packet_pts, hi_s, side="right"))
    win_pts = session.packet_pts[i0:i1]
    if len(win_pts) == 1:
        return round(min(upper_s, float(win_pts[0])), 3)
    if len(win_pts) == 0:
        return round(min(upper_s, coarse_s), 3)

    frames, pts_list = session.gray_window(lo_s, hi_s, tw, th)
    n = len(frames)
    if n < 2:
        return round(min(upper_s, coarse_s), 3)

    if direction == "exit":
        pre = frames[0]
        for k in range(1, n):
            if cells_differ(frames[k], pre, mask_cells, thresh, px_delta):
                return round(min(upper_s, pts_list[k]), 3)
        return round(min(upper_s, coarse_s), 3)

    post = frames[-1]
    for k in range(n - 2, -1, -1):
        if cells_differ(frames[k], post, mask_cells, thresh, px_delta):
            return round(min(upper_s, pts_list[k + 1]), 3)
    return round(min(upper_s, coarse_s), 3)
