"""Numbers as people read them, the same on the command line, in the processing log and in the app."""

from __future__ import annotations


def size(n: float) -> str:
    """A size in powers of 1000 with one decimal, such as 1.2 MB."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def clock(seconds: float) -> str:
    """A time as mm:ss, or h:mm:ss from one hour."""
    s = int(seconds)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m:02d}:{s % 60:02d}"


def span(start_s: float, end_s: float) -> str:
    """A stretch of time, such as 01:54–04:15; under a second shows as one time and how long, not 00:00–00:00."""
    start, end = clock(start_s), clock(end_s)
    return f"{start}–{end}" if start != end else f"{start} ({end_s - start_s:.1f} s)"
