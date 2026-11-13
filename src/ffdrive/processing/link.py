"""Step 4: link each sentence to the slide on screen while it was said."""

from __future__ import annotations

from dataclasses import replace

from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan

JOIN_GAP_S = 0.5  # neighbouring pieces of one showing this close together are joined


def _overlap(sentence: Sentence, span: SlideSpan) -> float:
    if sentence.end_s <= sentence.start_s:  # no length ("Sorry."): the span on screen at that moment
        return 1e-9 if span.start_s <= sentence.start_s < span.end_s else 0.0
    return min(sentence.end_s, span.end_s) - max(sentence.start_s, span.start_s)


def link(sentences: list[Sentence], spans: list[SlideSpan]) -> list[LinkedSentence]:
    """Each sentence with the slide it overlaps most; on equal overlap the earlier slide; None if no slide."""
    slides = sorted((sp for sp in spans if sp.kind is ScreenKind.SLIDE), key=lambda sp: sp.start_s)
    linked = []
    for sentence in sentences:
        best, best_overlap = None, 0.0
        for span in slides:
            overlap = _overlap(sentence, span)
            if overlap > best_overlap:  # strictly more, so the earlier slide keeps a tie
                best, best_overlap = span.slide_id, overlap
        linked.append(LinkedSentence(sentence, best))
    return linked


def merge_adjacent(spans: list[SlideSpan]) -> list[SlideSpan]:
    """Neighbouring spans of the same slide and kind, at most 0.5 s apart, joined into one."""
    out: list[SlideSpan] = []
    for span in spans:
        prev = out[-1] if out else None
        if (prev is not None and prev.slide_id == span.slide_id and prev.kind is span.kind
                and span.start_s - prev.end_s <= JOIN_GAP_S):
            out[-1] = replace(prev, end_s=max(prev.end_s, span.end_s))
        else:
            out.append(span)
    return out
