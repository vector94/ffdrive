"""Speech-to-screen alignment helpers: spoken context lookup, enumerative cues, and unbacked deictic gaps."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

from ffdrive.core.models import Sentence

_DEICTIC_PATTERNS: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "explicit visual pointer",
        1.0,
        re.compile(
            r"\b(?:look at|take a look at|as you can see|here you can see|as shown|shown here|"
            r"on (?:this|the) (?:slide|screen|chart|diagram|table|graph|code|terminal|architecture)|"
            r"in (?:this|the) (?:chart|diagram|table|graph|figure|example|snippet))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "CJK visual pointer",
        1.0,
        re.compile(r"(?:请看|大家看|看一下|如图所示|如表所示|画面中|屏幕上|这张图|这张表)"),
    ),
    (
        "technical spec or metric",
        0.65,
        re.compile(
            r"\b(?:\d+(?:\.\d+)?\s*(?:%|ms|s|GB|MB|TB|KB|fps|Hz|x)\b|"
            r"step\s+\d+|architecture|pipeline|workflow|benchmark|formula|equation)\b",
            re.IGNORECASE,
        ),
    ),
)

_ENUMERATIVE_RE = re.compile(
    r"\b(?:first|second|third|fourth|next|finally|on the left|on the right|"
    r"whereas|compared to|versus|step\s*[1-9]|pillar|stage\s*[1-9])\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DeicticGap:
    """A spoken visual reference whose `[probe_start_s, probe_end_s]` interval has no captured slide yet."""

    probe_start_s: float
    probe_end_s: float
    anchor_s: float
    cue_label: str
    score: float
    spoken: str


def spoken_between(speech: Sequence[Sentence], start_s: float, end_s: float, *, pad_s: float = 1.0) -> str:
    """Concatenate spoken sentences overlapping `[start_s - pad_s, end_s + pad_s]`."""
    if not speech:
        return ""
    lo, hi = start_s - pad_s, end_s + pad_s
    parts = [
        s.text.strip()
        for s in speech
        if s.text.strip() and s.end_s > s.start_s and min(hi, s.end_s) > max(lo, s.start_s)
    ]
    return " ".join(parts)


def has_enumerative_cue(text: str) -> bool:
    """Whether `text` enumerates or contrasts separate items ('first... second...', 'on the left...')."""
    return bool(text and _ENUMERATIVE_RE.search(text))


def _interval_covered(start_s: float, end_s: float, spans: Sequence[tuple[float, float]]) -> bool:
    """Whether at least 50% of `[start_s, end_s]` is already covered by a captured slide span."""
    dur = max(0.1, end_s - start_s)
    covered = sum(max(0.0, min(end_s, b) - max(start_s, a)) for a, b in spans)
    return covered >= 0.50 * dur


def find_unbacked_deictic_gaps(
    speech: Sequence[Sentence],
    covered_spans: Sequence[tuple[float, float]],
    duration_s: float,
    *,
    max_gaps: int = 8,
) -> list[DeicticGap]:
    """Find uncovered timeline intervals where the speaker explicitly points to something visual on screen."""
    if not speech or duration_s <= 0.5:
        return []

    raw_hits: list[DeicticGap] = []
    for sent in speech:
        txt = sent.text.strip()
        if not txt or sent.end_s <= sent.start_s or sent.start_s >= duration_s:
            continue
        best_label = ""
        best_score = 0.0
        for label, weight, pat in _DEICTIC_PATTERNS:
            if pat.search(txt) and weight > best_score:
                best_label, best_score = label, weight
        if best_score <= 0.0:
            continue

        s0 = max(0.0, sent.start_s)
        s1 = min(duration_s, sent.end_s)
        if _interval_covered(s0, s1, covered_spans):
            continue

        p0, p1 = _clamp_to_uncovered_gap(max(0.0, s0 - 1.0), min(duration_s, s1 + 2.0), covered_spans, duration_s)
        if p1 - p0 < 0.8:
            continue
        raw_hits.append(
            DeicticGap(
                probe_start_s=round(p0, 3),
                probe_end_s=round(p1, 3),
                anchor_s=round(0.5 * (s0 + s1), 3),
                cue_label=best_label,
                score=best_score,
                spoken=txt,
            )
        )

    if not raw_hits:
        return []

    # Coalesce overlapping or adjacent gap probes within 1.5 s
    merged: list[DeicticGap] = [raw_hits[0]]
    for hit in raw_hits[1:]:
        prev = merged[-1]
        if hit.probe_start_s <= prev.probe_end_s + 1.5:
            p0, p1 = _clamp_to_uncovered_gap(
                min(prev.probe_start_s, hit.probe_start_s),
                max(prev.probe_end_s, hit.probe_end_s),
                covered_spans,
                duration_s,
            )
            if p1 - p0 >= 0.8:
                combined_txt = f"{prev.spoken} {hit.spoken}".strip()
                merged[-1] = DeicticGap(
                    probe_start_s=round(p0, 3),
                    probe_end_s=round(p1, 3),
                    anchor_s=prev.anchor_s if prev.score >= hit.score else hit.anchor_s,
                    cue_label=prev.cue_label if prev.score >= hit.score else hit.cue_label,
                    score=round(max(prev.score, hit.score) + 0.15, 3),
                    spoken=combined_txt[:420],
                )
                continue
        merged.append(hit)

    ranked = sorted(merged, key=lambda g: (-g.score, g.probe_start_s))
    return sorted(ranked[:max_gaps], key=lambda g: g.probe_start_s)


def _clamp_to_uncovered_gap(
    p0: float, p1: float, covered_spans: Sequence[tuple[float, float]], duration_s: float
) -> tuple[float, float]:
    """Clip `[p0, p1]` to the largest sub-interval that does not overlap any existing `covered_spans`."""
    lo, hi = max(0.0, p0), min(duration_s, p1)
    if hi <= lo:
        return 0.0, 0.0
    free: list[tuple[float, float]] = [(lo, hi)]
    for a, b in sorted(covered_spans):
        if b <= lo or a >= hi:
            continue
        nxt: list[tuple[float, float]] = []
        for x0, x1 in free:
            if b <= x0 or a >= x1:
                nxt.append((x0, x1))
            else:
                if a > x0:
                    nxt.append((x0, a))
                if b < x1:
                    nxt.append((b, x1))
        free = nxt
        if not free:
            return 0.0, 0.0
    return max(free, key=lambda seg: seg[1] - seg[0])
