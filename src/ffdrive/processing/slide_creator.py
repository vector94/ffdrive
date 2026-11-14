"""Smart Slide Creator: turn any recording (from the Catalogue or a standalone manifest/package) into an editable
widescreen PowerPoint (.pptx) presentation or vector (.pdf) slide deck, completely offline.

Works across every recovery tier:
1. Full visual recordings (with lossless WebP/PNG/PDF slides + speaker narration).
2. Hybrid recordings (slides interleaved with slide-free spoken discussions).
3. Pure spoken meetings with zero visual slides on screen (smart topic chaptering, title distillation, MMR bullets).
4. Total disaster recovery where original video, audio, and slide image files have all been deleted.
"""

from __future__ import annotations

import html
import io
import json
import math
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import ScreenKind
from ffdrive.core.readable import clock
from ffdrive.core.words import words_of
from ffdrive.processing.library import slide_picture
from ffdrive.processing.package import PAGE_KEYS, find_package

DeckFormat = Literal["pptx", "pdf"]

# Widescreen 16:9 dimensions: 13.333" x 7.5" (960 x 540 pt) in PPTX; 1280 x 720 pt in PDF.
PPTX_WIDTH_PT = 960.0
PPTX_HEIGHT_PT = 540.0
PDF_WIDTH_PT = 1280.0
PDF_HEIGHT_PT = 720.0
FONT_FAMILY = "Calibri"

# Executive theme palette
RGB_DEEP_SLATE = RGBColor(0x0F, 0x17, 0x2A)       # #0F172A
RGB_SLATE_DARK_CARD = RGBColor(0x1E, 0x29, 0x3B)  # #1E293B
RGB_SLATE_BORDER = RGBColor(0x33, 0x41, 0x55)     # #334155
RGB_COBALT = RGBColor(0x25, 0x63, 0xEB)           # #2563EB
RGB_COBALT_SOFT_BG = RGBColor(0xEF, 0xF6, 0xFF)   # #EFF6FF
RGB_COBALT_SOFT_BD = RGBColor(0xBF, 0xDB, 0xFE)   # #BFDBFE
RGB_SKY_ACCENT = RGBColor(0x60, 0xA5, 0xFA)       # #60A5FA
RGB_CARD_LIGHT = RGBColor(0xF8, 0xFA, 0xFC)       # #F8FAFC
RGB_CARD_BORDER = RGBColor(0xE2, 0xE8, 0xF0)      # #E2E8F0
RGB_WHITE = RGBColor(0xFF, 0xFF, 0xFF)            # #FFFFFF
RGB_TEXT_DARK = RGBColor(0x0F, 0x17, 0x2A)        # #0F172A
RGB_TEXT_BODY = RGBColor(0x1E, 0x29, 0x3B)        # #1E293B
RGB_TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)       # #64748B
RGB_TEXT_ICE = RGBColor(0xF8, 0xFA, 0xFC)         # #F8FAFC
RGB_TEXT_SLATE_LT = RGBColor(0x94, 0xA3, 0xB8)    # #94A3B8


class SlideCreationError(Exception):
    """Raised when a slide deck cannot be created from the given recording or manifest."""


@dataclass(frozen=True)
class CreatedDeckReport:
    output_path: Path
    format: DeckFormat
    total_slides: int
    captured_slides: int
    synthesized_slides: int
    size_bytes: int
    speakers: tuple[str, ...]


# --- Internal planning structures -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Utterance:
    start_s: float
    end_s: float
    text: str
    speaker: str | None = None
    slide_id: int | None = None
    unsure: bool = False


@dataclass(frozen=True)
class _RawVisualSpan:
    slide_id: int
    start_s: float
    end_s: float
    text: str
    notes: str = ""
    page_number: int | None = None
    png_bytes: bytes | None = None
    image_size: tuple[int, int] | None = None


@dataclass(frozen=True)
class _RecordingInput:
    title: str
    source_name: str
    duration_s: float
    visual_spans: list[_RawVisualSpan]
    utterances: list[_Utterance]


@dataclass
class _VisualAccumulator:
    slide_id: int
    text: str
    notes: str
    page_number: int | None
    png_bytes: bytes | None
    image_size: tuple[int, int] | None
    intervals: list[tuple[float, float]] = field(default_factory=list)
    utterances: list[_Utterance] = field(default_factory=list)

    def add_interval(self, start_s: float, end_s: float) -> None:
        if self.intervals and start_s - self.intervals[-1][1] <= 1.0:
            prev_start, prev_end = self.intervals[-1]
            self.intervals[-1] = (prev_start, max(prev_end, end_s))
        else:
            self.intervals.append((start_s, end_s))


@dataclass(frozen=True)
class _PlannedSlide:
    kind: Literal["title", "captured", "topic", "takeaways"]
    title: str
    badge_kind: str
    time_label: str
    bullets: tuple[str, ...]
    notes: str
    secondary_title: str = ""
    secondary_bullets: tuple[str, ...] = ()
    timeline_items: tuple[str, ...] = ()
    subtitle_meta: str = ""
    png_bytes: bytes | None = None
    image_size: tuple[int, int] | None = None


@dataclass(frozen=True)
class _DeckPlan:
    title: str
    source_name: str
    duration_s: float
    speakers: tuple[str, ...]
    slides: tuple[_PlannedSlide, ...]
    captured_slides: int
    synthesized_slides: int


# --- NLP constants & regexes ------------------------------------------------------------------------------------------

_STOPWORDS = frozenset({
    "a", "about", "above", "actually", "after", "again", "against", "all", "almost", "also", "although", "always",
    "am", "among", "an", "and", "another", "any", "anyone", "anything", "are", "around", "as", "at", "back",
    "basically", "be", "became", "because", "become", "been", "before", "being", "below", "between", "both", "but",
    "by", "can", "cannot", "could", "did", "do", "does", "doing", "done", "down", "during", "each", "either",
    "else", "enough", "etc", "even", "ever", "every", "everyone", "everything", "few", "first", "folks", "for",
    "from", "further", "get", "gets", "getting", "give", "given", "go", "going", "good", "got", "guys", "had",
    "has", "have", "having", "he", "hello", "her", "here", "hers", "hey", "hi", "him", "his", "honestly", "how",
    "however", "i", "if", "in", "into", "is", "it", "its", "itself", "just", "keep", "kind", "know", "let", "lets",
    "like", "literally", "look", "looking", "lot", "made", "make", "makes", "making", "many", "may", "maybe", "me",
    "mean", "might", "more", "morning", "most", "mostly", "much", "my", "myself", "no", "nor", "not", "now", "of",
    "off", "often", "oh", "ok", "okay", "on", "once", "one", "only", "onto", "or", "other", "others", "ought",
    "our", "ours", "out", "over", "own", "part", "people", "perhaps", "please", "pretty", "put", "quite", "rather",
    "really", "right", "said", "same", "saw", "say", "saying", "says", "see", "seeing", "seem", "seems", "seen",
    "several", "shall", "she", "showing", "shown", "shows", "since", "slide", "so", "some", "somebody", "someone",
    "something", "sometimes", "sort", "still", "such", "sure", "take", "taken", "taking", "talk", "talking", "team",
    "tell", "than", "thank", "thanks", "that", "the", "their", "theirs", "them", "themselves", "then", "there",
    "therefore", "these", "they", "thing", "things", "think", "thinking", "this", "those", "though", "through",
    "thus", "today", "together", "too", "took", "toward", "towards", "uh", "um", "under", "until", "up", "upon",
    "us", "use", "used", "using", "very", "want", "wanted", "was", "way", "we", "well", "went", "were", "what",
    "whatever", "when", "where", "whether", "which", "while", "who", "whom", "whose", "why", "with", "within",
    "without", "would", "yeah", "yes", "yet", "you", "your", "yours",
})

_LEADING_FILLER_RE = re.compile(
    r"^(?:"
    r"um+|uh+|erm+|ah+|hmm+|"
    r"good\s+(?:morning|afternoon|evening)(?:\s+(?:everyone|everybody|team|folks|guys|all))?|"
    r"(?:hello|hi|hey)(?:\s+(?:everyone|everybody|team|folks|guys|all|there))?|"
    r"(?:okay|ok|all\s+right|alright)(?:\s+(?:guys|team|folks|everyone|so|then|now))?|"
    r"so\s+basically|basically|actually|honestly|literally|"
    r"you\s+know|i\s+mean|let'?s\s+see|sort\s+of|kind\s+of|"
    r"(?:yeah|yes|yep|right|well|so|now|and\s+so|and\s+then)(?=\s|,)"
    r")[\s,.:;—–-]*",
    re.IGNORECASE,
)

_TRAILING_FILLER_RE = re.compile(
    r"[\s,;—–-]+(?:right|you\s+know|okay|ok|i\s+think|so\s+yeah|uh|um)\s*[.?!]*$",
    re.IGNORECASE,
)

_PHATIC_ONLY_RE = re.compile(
    r"^(?:thank(?:s|\s+you)(?:\s+very\s+much|\s+everyone|\s+team|\s+\w+)?|"
    r"let(?:'?s|\s+us)\s+(?:get\s+started|begin|jump\s+in|kick\s+off)(?:\s+today|\s+now)?|"
    r"can\s+(?:everyone|you(?:\s+all)?)\s+(?:hear|see)\s+(?:me|my\s+screen|this)|"
    r"next\s+slide(?:\s+please)?|"
    r"sounds?\s+good|makes?\s+sense|no\s+questions?|any\s+questions?|"
    r"welcome\s+(?:everyone|team|back)|glad\s+to\s+be\s+here)[.?!]*$",
    re.IGNORECASE,
)

_TRANSITION_CUE_RE = re.compile(
    r"^(?:next\s+(?:topic|item|section|point|up)|moving\s+on(?:\s+to)?|turning\s+to|"
    r"switching\s+(?:gears|to)|now\s+let'?s\s+(?:look\s+at|discuss|talk\s+about|move\s+to|turn\s+to)|"
    r"let'?s\s+(?:move\s+on|shift\s+to|discuss|talk\s+about|review)|"
    r"second(?:ly)?|third(?:ly)?|finally|lastly|on\s+the\s+other\s+hand|"
    r"regarding|for\s+our\s+next|in\s+terms\s+of|wrapping\s+up|to\s+summarize)\b",
    re.IGNORECASE,
)

_TOPIC_INTRO_CAPTURE_RE = re.compile(
    r"^(?:moving\s+on\s+to|next\s+(?:topic|item|up)\s+(?:is\s+)?|turning\s+to|"
    r"let'?s\s+(?:discuss|talk\s+about|review|look\s+at|cover|focus\s+on)|"
    r"we\s+(?:are\s+going\s+to|will|need\s+to|want\s+to)\s+(?:discuss|review|cover|focus\s+on)|"
    r"regarding|focusing\s+on|updates?\s+on|our\s+(?:plan|strategy|roadmap)\s+for)\s+([^;:!?]+)",
    re.IGNORECASE,
)

_METRIC_RE = re.compile(
    r"(?:[$€£]\s*\d+(?:[.,]\d+)?(?:\s*[kKmMbB])?\b|"
    r"\b(?:EUR|USD|SEK|GBP)\s*\d+(?:[.,]\d+)?(?:\s*[kKmMbB])?\b|"
    r"\b\d+(?:[.,]\d+)?\s*(?:%|°[cCfF])(?=\s|$|[.,;:!?)])|"
    r"\b\d+(?:[.,]\d+)?\s*(?:ms|s|sec|mins?|hrs?|kbit/s|kbps|mbps|gbps|kb|mb|gb|tb|pb|"
    r"hz|khz|mhz|ghz|kw|mw|dbm|db|x)\b|"
    r"\b(?:Q[1-4]|FY\s?\d{2,4}|20[2-3]\d)\b|"
    r"\b\d+(?:[.,]\d+)?[kKmMbB]\b)",
    re.IGNORECASE,
)

_TECH_CODE_RE = re.compile(
    r"(?:\b(?:Radio|IEEE|RFC|ISO|IEC|3GPP|PR|Issue|Release|Version|Node|Tier|Phase|Level)\s+[#vV]?[A-Za-z0-9._-]+\b|"
    r"\b(?:SHA|AES|RSA|TLS|HTTP|IPv|Wi-Fi|H\.26)[-/]?\d+(?:\.\d+)*\b|"
    r"\bv\d+(?:\.\d+)+\b|"
    r"\b[A-Z]{2,6}-\d{2,6}\b|"
    r"\b[A-Z]{2,}(?:\s+[A-Z0-9]{2,})*\b|"
    r"\b[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+\b)"
)

_ACTION_CUE_RE = re.compile(
    r"\b(?:will|must|need\s+to|needs\s+to|should|going\s+to|plan(?:ning)?(?:\s+to)?|target(?:ing|ed)?|"
    r"launch(?:ing|ed)?|mov(?:e|ing)(?!\s+on\b)|migrat(?:e|ing|ion)|reduc(?:e|ing|ed)|cut(?:ting)?|fix(?:ing|ed)?|"
    r"sav(?:e|ing|ed)|ship(?:ping|ped)?|deploy(?:ing|ed)?|decid(?:e|ed)|agre(?:e|ed)|approv(?:e|ed)|"
    r"commit(?:ted|ting)?|prioritiz(?:e|ing|ed)|schedul(?:e|ed|ing)|assign(?:ed)?|deliver(?:ing|ed)?|"
    r"implement(?:ing|ed)?|upgrad(?:e|ing|ed)|action\s+item|next\s+step|follow[- ]up)\b",
    re.IGNORECASE,
)

_TITLE_LOWER_WORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "nor", "of", "on", "onto", "or",
    "per", "to", "up", "via", "vs", "with",
})

_DANGLING_TAIL_WORDS = frozenset({
    "&", "+", "-", "/", "<", "=", ">", "a", "an", "and", "are", "as", "at", "be", "because", "been", "but",
    "by", "for", "from", "has", "have", "if", "in", "into", "is", "it", "its", "of", "on", "or", "our", "so",
    "than", "that", "the", "their", "this", "to", "unto", "up", "very", "vs", "was", "we", "were", "when",
    "where", "which", "while", "who", "with", "would",
})

_LEADING_CLAUSE_SUBJECT_RE = re.compile(
    r"^(?:we\s+(?:also\s+)?(?:are\s+going\s+to|are\s+planning\s+to|need\s+to|want\s+to|have\s+to|will|can|should|"
    r"have|had|are|were)|"
    r"this\s+(?:slide\s+)?(?:shows?|covers?|explains?|is\s+about|is)|"
    r"here\s+(?:we\s+(?:have|see|can\s+see)|is|are)|"
    r"there\s+(?:is|are|was|were)|"
    r"it\s+(?:is|was|will\s+be))\s+",
    re.IGNORECASE,
)

_COMMON_CAPITALIZED_WORDS = frozenset({
    "A", "All", "Also", "An", "And", "Another", "Any", "Are", "As", "At", "awesome", "Basically", "Because",
    "Before", "Both", "But", "By", "Can", "Could", "Current", "Currently", "Do", "Does", "During", "Each",
    "Even", "Every", "Executive", "Figure", "Finally", "First", "For", "From", "Good", "Great", "Have", "He",
    "Hello", "Here", "Hey", "Hi", "How", "However", "I", "If", "In", "Instead", "Into", "Is", "It", "Its",
    "Just", "Key", "Last", "Let", "Lets", "Like", "Many", "May", "Monday", "More", "Morning", "Most", "Moving",
    "My", "New", "Next", "No", "Not", "Notes", "Now", "Of", "Okay", "On", "Once", "One", "Only", "Or", "Other",
    "Our", "Out", "Over", "Overview", "Page", "Please", "Right", "Second", "See", "She", "Should", "Since",
    "Slide", "So", "Some", "Speaker", "Summary", "Sure", "Take", "Team", "Thank", "Thanks", "That", "The",
    "Their", "Then", "There", "These", "They", "Third", "This", "Those", "Through", "Thursday", "Today",
    "Total", "Tuesday", "Two", "Under", "Up", "Us", "Use", "Using", "Very", "Visual", "We", "Wednesday",
    "Well", "Were", "What", "When", "Where", "Which", "While", "Who", "Why", "Will", "With", "Within",
    "Without", "Would", "Yeah", "Yes", "Yet", "You", "Your", "January", "February", "March", "April", "June",
    "July", "August", "September", "October", "November", "December", "Friday", "Saturday", "Sunday",
})


# --- Public Entrypoints -----------------------------------------------------------------------------------------------

def create_recording_slides(
    catalogue: Catalogue,
    recording_id: int,
    target: Path,
    *,
    data_dir: Path,
    out_dir: Path,
    fmt: DeckFormat = "pptx",
    include_images: bool = True,
) -> CreatedDeckReport:
    """Create a polished widescreen `.pptx` or `.pdf` slide deck for `recording_id` in the Catalogue."""
    _validate_format(fmt)
    try:
        src = catalogue.source(recording_id)
    except KeyError:
        raise SlideCreationError(f"recording {recording_id} is not in the catalogue") from None
    if src.kind != "recording":
        raise SlideCreationError(f"{src.path.name} is a {src.kind}, not a recording")

    data_dir = Path(data_dir).resolve()
    out_dir = Path(out_dir).resolve()
    target = Path(target).resolve()

    package = find_package(out_dir, src.path, src.sha256)
    if package is None:
        meta = catalogue.package_meta(recording_id)
        if meta is not None and meta.package_dir.is_dir():
            package = meta.package_dir
    manifest = _read_manifest(package / "manifest.json") if package is not None else None

    pkg_slide_images: dict[int, Path] = {}
    if include_images and package is not None and manifest is not None:
        for entry in manifest.get("slides", ()):
            sid = entry.get("slide_id")
            rel = entry.get("image")
            if isinstance(sid, int) and isinstance(rel, str):
                cand = (package / rel).resolve()
                if cand.is_relative_to(package.resolve()) and cand.is_file():
                    pkg_slide_images[sid] = cand

    raw_duration = _catalogue_duration(catalogue, recording_id, manifest)
    spans = catalogue.spans_for(recording_id)
    linked = catalogue.sentences_for(recording_id)

    utterances = [
        _Utterance(
            start_s=max(0.0, float(ls.sentence.start_s)),
            end_s=max(float(ls.sentence.start_s), float(ls.sentence.end_s)),
            text=ls.sentence.text.strip(),
            speaker=(ls.sentence.speaker.strip() if ls.sentence.speaker and ls.sentence.speaker.strip() else None),
            slide_id=ls.slide_id,
            unsure=bool(ls.sentence.unsure),
        )
        for ls in linked
        if ls.sentence.text and ls.sentence.text.strip()
    ]

    image_cache: dict[int, tuple[bytes, tuple[int, int]] | None] = {}
    visual_spans: list[_RawVisualSpan] = []
    for span in spans:
        if span.end_s <= span.start_s:
            continue
        if span.kind is ScreenKind.SLIDE and span.slide_id is not None:
            slide = catalogue.get_slide(span.slide_id)
            png_bytes: bytes | None = None
            image_size: tuple[int, int] | None = None
            if include_images:
                if span.slide_id not in image_cache:
                    pic_path = _safe_slide_picture(catalogue, span.slide_id, data_dir) or pkg_slide_images.get(span.slide_id)
                    image_cache[span.slide_id] = _load_image_as_png(pic_path) if pic_path is not None else None
                cached = image_cache[span.slide_id]
                if cached is not None:
                    png_bytes, image_size = cached
            text = (slide.read_text if slide.read_text is not None else slide.text) or ""
            visual_spans.append(
                _RawVisualSpan(
                    slide_id=span.slide_id,
                    start_s=float(span.start_s),
                    end_s=float(span.end_s),
                    text=text.strip(),
                    notes=(slide.notes or "").strip(),
                    page_number=slide.page_number,
                    png_bytes=png_bytes,
                    image_size=image_size,
                )
            )

    if not spans and not utterances and (raw_duration is None or raw_duration <= 0):
        raise SlideCreationError(f"{src.path.name} has no processed timeline or transcript metadata")

    max_end = max(
        [raw_duration or 0.0]
        + [float(s.end_s) for s in spans]
        + [u.end_s for u in utterances]
    )
    inp = _RecordingInput(
        title=_clean_recording_title(src.path.name),
        source_name=src.path.name,
        duration_s=max(0.0, max_end),
        visual_spans=visual_spans,
        utterances=utterances,
    )
    plan = _plan_deck(inp)
    return _render_deck(plan, target, fmt=fmt)


def create_manifest_slides(
    manifest_or_package: Path,
    target: Path,
    *,
    fmt: DeckFormat = "pptx",
    include_images: bool = True,
) -> CreatedDeckReport:
    """Create a `.pptx` or `.pdf` slide deck directly from a `.ffdrive` package folder or standalone `manifest.json`."""
    _validate_format(fmt)
    source_path = Path(manifest_or_package).resolve()
    manifest_file = source_path / "manifest.json" if source_path.is_dir() else source_path
    if not manifest_file.is_file():
        raise SlideCreationError(f"no manifest.json found at {source_path}")
    manifest = _read_manifest(manifest_file)
    if manifest is None:
        raise SlideCreationError(f"{manifest_file} is not a valid ffdrive manifest")

    src_meta = manifest.get("source") or {}
    if src_meta.get("kind") != "recording":
        raise SlideCreationError(f"{src_meta.get('name', manifest_file.name)} is not a recording manifest")

    base_dir = manifest_file.parent.resolve()
    source_name = str(src_meta.get("name") or base_dir.stem or "Recording")
    raw_duration = float(src_meta["duration_s"]) if src_meta.get("duration_s") is not None else None

    utterances: list[_Utterance] = []
    for raw_s in manifest.get("sentences", ()):
        if not isinstance(raw_s, dict):
            continue
        txt = str(raw_s.get("text") or "").strip()
        if not txt:
            continue
        start_s = max(0.0, float(raw_s.get("start", 0.0)))
        end_s = max(start_s, float(raw_s.get("end", start_s)))
        raw_speaker = raw_s.get("speaker")
        speaker = str(raw_speaker).strip() if raw_speaker and str(raw_speaker).strip() else None
        raw_sid = raw_s.get("slide_id")
        slide_id = int(raw_sid) if isinstance(raw_sid, int) else None
        utterances.append(
            _Utterance(
                start_s=start_s,
                end_s=end_s,
                text=txt,
                speaker=speaker,
                slide_id=slide_id,
                unsure=bool(raw_s.get("unsure", False)),
            )
        )

    visual_spans: list[_RawVisualSpan] = []
    for idx, slide_entry in enumerate(manifest.get("slides", ()), start=1):
        if not isinstance(slide_entry, dict):
            continue
        raw_sid = slide_entry.get("slide_id")
        slide_id = int(raw_sid) if isinstance(raw_sid, int) else idx
        text = str(slide_entry.get("read_text") or slide_entry.get("text") or "").strip()
        notes = str(slide_entry.get("notes") or "").strip()
        page_no = _manifest_slide_page(slide_entry)
        png_bytes: bytes | None = None
        image_size: tuple[int, int] | None = None
        if include_images:
            loaded = _load_manifest_slide_png(slide_entry, base_dir)
            if loaded is not None:
                png_bytes, image_size = loaded

        for pair in slide_entry.get("spans", ()):
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and float(pair[1]) > float(pair[0]):
                visual_spans.append(
                    _RawVisualSpan(
                        slide_id=slide_id,
                        start_s=max(0.0, float(pair[0])),
                        end_s=float(pair[1]),
                        text=text,
                        notes=notes,
                        page_number=page_no,
                        png_bytes=png_bytes,
                        image_size=image_size,
                    )
                )

    speaker_ends = [
        float(sp.get("end", 0.0))
        for sp in manifest.get("speaker_only", ())
        if isinstance(sp, dict) and float(sp.get("end", 0.0)) > float(sp.get("start", 0.0))
    ]
    if not visual_spans and not utterances and not speaker_ends and (raw_duration is None or raw_duration <= 0):
        raise SlideCreationError(f"{source_name} has no timeline or transcript metadata in manifest")

    max_end = max(
        [raw_duration or 0.0]
        + [s.end_s for s in visual_spans]
        + speaker_ends
        + [u.end_s for u in utterances]
    )
    inp = _RecordingInput(
        title=_clean_recording_title(source_name),
        source_name=source_name,
        duration_s=max(0.0, max_end),
        visual_spans=visual_spans,
        utterances=utterances,
    )
    plan = _plan_deck(inp)
    return _render_deck(plan, Path(target).resolve(), fmt=fmt)


# --- Deck Planning, Chronological Merging & Smart Synthesis -----------------------------------------------------------

def _plan_deck(inp: _RecordingInput) -> _DeckPlan:
    utterances = sorted(inp.utterances, key=lambda u: (u.start_s, u.end_s))
    speakers = tuple(dict.fromkeys(u.speaker for u in utterances if u.speaker))
    corpus_idf = _build_corpus_idf(inp.visual_spans, utterances)

    # 1. Sort & merge immediately adjacent visual spans of the exact same slide_id (sub-2s flicker gaps).
    ordered_visual = sorted(inp.visual_spans, key=lambda s: (s.start_s, s.end_s))
    coalesced_visual: list[_RawVisualSpan] = []
    for sp in ordered_visual:
        if (
            coalesced_visual
            and coalesced_visual[-1].slide_id == sp.slide_id
            and sp.start_s - coalesced_visual[-1].end_s <= 2.0
        ):
            prev = coalesced_visual[-1]
            coalesced_visual[-1] = _RawVisualSpan(
                slide_id=prev.slide_id,
                start_s=prev.start_s,
                end_s=max(prev.end_s, sp.end_s),
                text=prev.text or sp.text,
                notes=prev.notes or sp.notes,
                page_number=prev.page_number,
                png_bytes=prev.png_bytes or sp.png_bytes,
                image_size=prev.image_size or sp.image_size,
            )
        else:
            coalesced_visual.append(sp)

    # 2. Match utterances to overlapping visual spans; unmatched utterances belong to slide-free stretches.
    span_utts: list[list[_Utterance]] = [[] for _ in coalesced_visual]
    unassigned_utts: list[_Utterance] = []
    for utt in utterances:
        best_idx: int | None = None
        best_ov = 0.0
        for idx, vsp in enumerate(coalesced_visual):
            ov = _utterance_overlap(utt.start_s, utt.end_s, vsp.start_s, vsp.end_s)
            if ov > best_ov or (ov > 0 and ov == best_ov and utt.slide_id == vsp.slide_id):
                best_ov = ov
                best_idx = idx
        if best_idx is not None and best_ov > 0:
            span_utts[best_idx].append(utt)
        else:
            unassigned_utts.append(utt)

    # 3. Walk timeline chronologically, interleaving visual slide blocks and slide-free spoken stretches.
    raw_timeline: list[_VisualAccumulator | list[_Utterance]] = []
    orphan_utts: list[_Utterance] = []

    if not coalesced_visual:
        # Pure spoken meeting (ZERO slides on screen)
        if unassigned_utts:
            for seg in _segment_utterances_into_topics(unassigned_utts, corpus_idf):
                raw_timeline.append(seg)
    else:
        cursor = 0.0
        for idx, vsp in enumerate(coalesced_visual):
            if vsp.start_s > cursor:
                gap_utts = [u for u in unassigned_utts if cursor - 1e-6 <= u.start_s < vsp.start_s]
                gap_len = vsp.start_s - cursor
                if gap_utts and (gap_len >= 8.0 or len(gap_utts) >= 3):
                    for seg in _segment_utterances_into_topics(gap_utts, corpus_idf):
                        raw_timeline.append(seg)
                else:
                    orphan_utts.extend(gap_utts)
            acc = _VisualAccumulator(
                slide_id=vsp.slide_id,
                text=vsp.text,
                notes=vsp.notes,
                page_number=vsp.page_number,
                png_bytes=vsp.png_bytes,
                image_size=vsp.image_size,
                intervals=[(vsp.start_s, vsp.end_s)],
                utterances=list(span_utts[idx]),
            )
            raw_timeline.append(acc)
            cursor = max(cursor, vsp.end_s)

        tail_utts = [u for u in unassigned_utts if u.start_s >= cursor - 1e-6]
        tail_end = max([inp.duration_s, cursor] + [u.end_s for u in tail_utts])
        if tail_utts:
            if tail_end - cursor >= 8.0 or len(tail_utts) >= 3:
                for seg in _segment_utterances_into_topics(tail_utts, corpus_idf):
                    raw_timeline.append(seg)
            else:
                orphan_utts.extend(tail_utts)

    # 4. Deduplicate consecutive or briefly revisited occurrences of the same visual slide_id.
    deduped_timeline: list[_VisualAccumulator | list[_Utterance]] = []
    first_by_slide_id: dict[int, _VisualAccumulator] = {}

    for item in raw_timeline:
        if isinstance(item, list):
            deduped_timeline.append(item)
            continue

        # Consecutive block with identical slide_id -> merge directly
        if (
            deduped_timeline
            and isinstance(deduped_timeline[-1], _VisualAccumulator)
            and deduped_timeline[-1].slide_id == item.slide_id
        ):
            prev_acc = deduped_timeline[-1]
            for s0, s1 in item.intervals:
                prev_acc.add_interval(s0, s1)
            prev_acc.utterances.extend(item.utterances)
            continue

        # Earlier occurrence of the exact same slide_id exists -> fold brief revisit (<2 sentences or zero novel words)
        earlier = first_by_slide_id.get(item.slide_id)
        if earlier is not None:
            revisit_dur = sum(s1 - s0 for s0, s1 in item.intervals)
            earlier_words = set(_content_words(" ".join([earlier.text] + [u.text for u in earlier.utterances])))
            revisit_words = set(_content_words(" ".join(u.text for u in item.utterances)))
            novel_revisit_words = revisit_words - earlier_words
            if len(item.utterances) < 2 or (revisit_dur <= 15.0 and len(item.utterances) <= 2) or len(novel_revisit_words) < 3:
                for s0, s1 in item.intervals:
                    earlier.add_interval(s0, s1)
                earlier.utterances.extend(item.utterances)
                continue

        first_by_slide_id.setdefault(item.slide_id, item)
        deduped_timeline.append(item)

    # Attach any short bridge utterances (<8s gap adjacent to slides) to the closest visual slide's transcript notes.
    visual_blocks = [b for b in deduped_timeline if isinstance(b, _VisualAccumulator)]
    if orphan_utts and visual_blocks:
        for orphan in orphan_utts:
            nearest = min(
                visual_blocks,
                key=lambda b: min(_interval_distance(orphan.start_s, orphan.end_s, s0, s1) for s0, s1 in b.intervals),
            )
            nearest.utterances.append(orphan)
        for vb in visual_blocks:
            vb.utterances.sort(key=lambda u: (u.start_s, u.end_s))

    # 5. Materialize content slides (captured visual slides + synthesized spoken topic slides).
    content_slides: list[_PlannedSlide] = []
    chapter_entries: list[tuple[str, str]] = []  # (time_label, title)
    captured_count = 0
    topic_count = 0

    for item in deduped_timeline:
        if isinstance(item, _VisualAccumulator):
            captured_count += 1
            slide_obj = _build_captured_slide(item, captured_count, corpus_idf)
            content_slides.append(slide_obj)
            chapter_entries.append((slide_obj.time_label, slide_obj.title))
        else:
            topic_count += 1
            slide_obj = _build_topic_slide(item, topic_count, corpus_idf)
            content_slides.append(slide_obj)
            chapter_entries.append((slide_obj.time_label, slide_obj.title))

    # 6. Build Slide 1 (Executive Title & Overview) and optional Final Slide (Key Takeaways, Metrics & Action Items).
    include_takeaways = len(utterances) >= 2 or captured_count >= 2
    overview_slide = _build_executive_title_slide(
        inp=inp,
        speakers=speakers,
        captured_count=captured_count,
        topic_count=topic_count,
        chapters=chapter_entries,
        corpus_idf=corpus_idf,
        utterances=utterances,
    )

    all_slides: list[_PlannedSlide] = [overview_slide, *content_slides]
    if include_takeaways:
        takeaways_slide = _build_takeaways_slide(
            inp=inp,
            utterances=utterances,
            chapters=chapter_entries,
            speakers=speakers,
            corpus_idf=corpus_idf,
        )
        all_slides.append(takeaways_slide)

    synthesized_count = len(all_slides) - captured_count
    return _DeckPlan(
        title=inp.title,
        source_name=inp.source_name,
        duration_s=inp.duration_s,
        speakers=speakers,
        slides=tuple(all_slides),
        captured_slides=captured_count,
        synthesized_slides=synthesized_count,
    )


def _build_executive_title_slide(
    *,
    inp: _RecordingInput,
    speakers: tuple[str, ...],
    captured_count: int,
    topic_count: int,
    chapters: list[tuple[str, str]],
    corpus_idf: dict[str, float],
    utterances: list[_Utterance],
) -> _PlannedSlide:
    dur_label = clock(inp.duration_s)
    meta_parts = [f"Duration: {dur_label}"]
    if speakers:
        shown_speakers = ", ".join(speakers[:5]) + (f" +{len(speakers) - 5}" if len(speakers) > 5 else "")
        meta_parts.append(f"Speakers: {shown_speakers}")
    meta_parts.append(f"Source: {inp.source_name}")
    subtitle_meta = "   ·   ".join(meta_parts)

    # Gather candidate clauses across both spoken utterances and visual slide headlines/bullets for the 3-bullet overview.
    overview_candidates: list[tuple[float, str]] = []
    for vsp in inp.visual_spans:
        for line in _clean_slide_lines(vsp.text)[:3]:
            if len(words_of(line)) >= 3:
                overview_candidates.append((vsp.start_s, line))
    for utt in utterances:
        for clause in _split_clauses(utt.text):
            cleaned = _strip_conversational_filler(clause)
            if cleaned and not _PHATIC_ONLY_RE.match(cleaned):
                overview_candidates.append((utt.start_s, cleaned))

    overview_bullets = _select_mmr_clauses(
        overview_candidates,
        corpus_idf=corpus_idf,
        min_bullets=1,
        max_bullets=3,
        diversity_lambda=0.60,
    )
    if not overview_bullets:
        if utterances:
            overview_bullets = [_trim_bullet(_strip_conversational_filler(utterances[0].text) or utterances[0].text)]
        elif inp.visual_spans:
            overview_bullets = [f"{captured_count} visual slide(s) captured across {dur_label}."]
        else:
            overview_bullets = [f"Processed recording ({dur_label}); no spoken dialogue or visual slides detected."]

    notes_lines = [
        f"[00:00–{dur_label}] Executive Overview — {inp.title}",
        f"Source: {inp.source_name} | Duration: {dur_label}",
    ]
    if speakers:
        notes_lines.append(f"Speakers: {', '.join(speakers)}")
    notes_lines.append(f"Deck Composition: {captured_count} visual slide(s), {topic_count} synthesized spoken topic slide(s)")
    if chapters:
        notes_lines.append("")
        notes_lines.append("Chapter Index:")
        for t_lbl, ch_title in chapters:
            notes_lines.append(f"- [{t_lbl}] {ch_title}")

    return _PlannedSlide(
        kind="title",
        title=inp.title,
        badge_kind="EXECUTIVE BRIEFING",
        time_label=f"00:00–{dur_label}",
        bullets=tuple(overview_bullets),
        subtitle_meta=subtitle_meta,
        notes="\n".join(notes_lines),
    )


def _build_captured_slide(
    acc: _VisualAccumulator,
    ordinal: int,
    corpus_idf: dict[str, float],
) -> _PlannedSlide:
    time_label = ", ".join(f"{clock(s0)}–{clock(s1)}" for s0, s1 in acc.intervals)
    raw_lines = _clean_slide_lines(acc.text)

    if raw_lines:
        raw_title = raw_lines[0]
        body_source_lines = raw_lines[1:]
    else:
        raw_title = f"Page {acc.page_number}" if acc.page_number is not None else f"Captured Slide {ordinal}"
        body_source_lines = []

    slide_title = _trim_headline(raw_title, fallback=f"Captured Slide {ordinal}")

    # Distill clean, non-overflowing bullets from the remaining slide text (handles both bullet lists and huge OCR dumps).
    slide_bullets: list[str] = []
    expanded_clauses: list[tuple[float, str]] = []
    base_time = acc.intervals[0][0] if acc.intervals else 0.0
    for idx, ln in enumerate(body_source_lines):
        if len(ln) <= 135:
            expanded_clauses.append((base_time + idx * 0.01, ln))
        else:
            for sub_idx, cl in enumerate(_split_clauses(ln)):
                if cl.strip():
                    expanded_clauses.append((base_time + idx * 0.01 + sub_idx * 0.001, cl.strip()))

    if len(expanded_clauses) <= 5:
        seen_norm: set[str] = set()
        for _, cl in expanded_clauses:
            trimmed = _trim_bullet(cl)
            key = " ".join(words_of(trimmed))
            if trimmed and key and key not in seen_norm:
                seen_norm.add(key)
                slide_bullets.append(trimmed)
    else:
        slide_bullets = _select_mmr_clauses(
            expanded_clauses,
            corpus_idf=corpus_idf,
            min_bullets=3,
            max_bullets=5,
            diversity_lambda=0.70,
        )

    if not slide_bullets and acc.notes:
        for ln in _clean_slide_lines(acc.notes)[:3]:
            slide_bullets.append(_trim_bullet(ln))
    if not slide_bullets:
        slide_bullets = [slide_title]

    # Detect novel spoken facts/numbers/decisions NOT already written on the slide -> "Key Spoken Context"
    slide_word_bag = set(words_of(acc.text))
    slide_metrics = {m.lower() for m in _METRIC_RE.findall(acc.text)}
    novel_candidates: list[tuple[float, str]] = []
    for utt in acc.utterances:
        for clause in _split_clauses(utt.text):
            cleaned = _strip_conversational_filler(clause)
            if not cleaned or _PHATIC_ONLY_RE.match(cleaned):
                continue
            c_words = _content_words(cleaned)
            novel_words = [w for w in c_words if w not in slide_word_bag]
            clause_metrics = {m.lower() for m in _METRIC_RE.findall(cleaned)}
            has_novel_metric = bool(clause_metrics - slide_metrics)
            has_novel_code = any(
                tok.lower() not in acc.text.lower()
                for tok in _TECH_CODE_RE.findall(cleaned)
                if tok not in _COMMON_CAPITALIZED_WORDS
            )
            if has_novel_metric or has_novel_code or len(novel_words) >= 3:
                prefix = f"{utt.speaker}: " if utt.speaker else ""
                novel_candidates.append((utt.start_s, f"{prefix}{cleaned}"))

    max_spoken = 2 if acc.png_bytes is not None else 3
    spoken_context = _select_mmr_clauses(
        novel_candidates,
        corpus_idf=corpus_idf,
        min_bullets=1,
        max_bullets=max_spoken,
        diversity_lambda=0.68,
    )

    badge = f"PAGE {acc.page_number}" if acc.page_number is not None else f"VISUAL SLIDE {ordinal}"
    notes = _format_speaker_notes(
        time_label=time_label,
        heading=slide_title,
        original_notes=acc.notes,
        utterances=acc.utterances,
    )
    return _PlannedSlide(
        kind="captured",
        title=slide_title,
        badge_kind=badge,
        time_label=time_label,
        bullets=tuple(slide_bullets),
        secondary_title="Key Spoken Context" if spoken_context else "",
        secondary_bullets=tuple(spoken_context),
        notes=notes,
        png_bytes=acc.png_bytes,
        image_size=acc.image_size,
    )


def _build_topic_slide(
    utts: list[_Utterance],
    topic_ordinal: int,
    corpus_idf: dict[str, float],
) -> _PlannedSlide:
    start_s = utts[0].start_s
    end_s = max(u.end_s for u in utts)
    time_label = f"{clock(start_s)}–{clock(end_s)}"
    title = _synthesize_topic_title(utts, corpus_idf, topic_ordinal)

    clause_candidates: list[tuple[float, str]] = []
    for utt in utts:
        for clause in _split_clauses(utt.text):
            cleaned = _strip_conversational_filler(clause)
            if cleaned and not _PHATIC_ONLY_RE.match(cleaned):
                clause_candidates.append((utt.start_s, cleaned))

    if not clause_candidates:
        for utt in utts:
            raw = _strip_conversational_filler(utt.text) or utt.text.strip()
            if raw:
                clause_candidates.append((utt.start_s, raw))

    bullets = _select_mmr_clauses(
        clause_candidates,
        corpus_idf=corpus_idf,
        min_bullets=3,
        max_bullets=5,
        diversity_lambda=0.68,
    )
    if not bullets:
        bullets = ["Spoken discussion recorded during this chapter."]

    seg_speakers = tuple(dict.fromkeys(u.speaker for u in utts if u.speaker))
    figures = _extract_figures_and_entities_from_texts(
        [(u.start_s, u.text) for u in utts],
        exclude_names=set(seg_speakers),
        limit=5,
    )
    sidebar_bullets: list[str] = []
    if len(figures) >= 2:
        sidebar_bullets.extend(figures[:4])
        if seg_speakers:
            sidebar_bullets.append(f"Speakers: {', '.join(seg_speakers[:4])}")

    badge = f"SPOKEN TOPIC {topic_ordinal}"
    notes = _format_speaker_notes(
        time_label=time_label,
        heading=title,
        original_notes="",
        utterances=utts,
    )
    return _PlannedSlide(
        kind="topic",
        title=title,
        badge_kind=badge,
        time_label=time_label,
        bullets=tuple(bullets),
        secondary_title="Key Figures & Terms" if sidebar_bullets else "",
        secondary_bullets=tuple(sidebar_bullets),
        notes=notes,
    )


def _build_takeaways_slide(
    *,
    inp: _RecordingInput,
    utterances: list[_Utterance],
    chapters: list[tuple[str, str]],
    speakers: tuple[str, ...],
    corpus_idf: dict[str, float],
) -> _PlannedSlide:
    dur_label = clock(inp.duration_s)
    actions = _extract_action_items(utterances, inp.visual_spans, corpus_idf, limit=5)

    text_stream: list[tuple[float, str]] = [(u.start_s, u.text) for u in utterances]
    for vsp in inp.visual_spans:
        text_stream.append((vsp.start_s, vsp.text))
    figures = _extract_figures_and_entities_from_texts(
        text_stream,
        exclude_names=set(speakers),
        limit=6,
    )
    if not figures:
        if speakers:
            figures = [f"Participants: {', '.join(speakers)}", f"Total Duration: {dur_label}"]
        else:
            figures = [f"Total Duration: {dur_label}", f"Chapters Covered: {len(chapters)}"]

    timeline_items = [f"[{t_lbl}] {ch_title}" for t_lbl, ch_title in chapters[:6]]
    if len(chapters) > 6:
        timeline_items.append(f"+{len(chapters) - 6} more chapters")

    notes_lines = [
        f"[00:00–{dur_label}] Key Takeaways, Metrics & Action Items",
        "",
        "Key Decisions & Action Items:",
        *[f"- {a}" for a in actions],
        "",
        "Key Figures & Entities Mentioned:",
        *[f"- {f}" for f in figures],
    ]
    if chapters:
        notes_lines.append("")
        notes_lines.append("Complete Chapter Timeline:")
        for t_lbl, ch_title in chapters:
            notes_lines.append(f"- [{t_lbl}] {ch_title}")

    return _PlannedSlide(
        kind="takeaways",
        title="Key Takeaways, Metrics & Action Items",
        badge_kind="SUMMARY & ACTIONS",
        time_label=f"00:00–{dur_label}",
        bullets=tuple(actions),
        secondary_title="Key Figures & Entities Mentioned",
        secondary_bullets=tuple(figures),
        timeline_items=tuple(timeline_items),
        notes="\n".join(notes_lines),
    )


# --- Smart Topic Chaptering, Title Distillation & MMR Extractive Bullets ----------------------------------------------

def _segment_utterances_into_topics(
    utts: list[_Utterance],
    corpus_idf: dict[str, float],
) -> list[list[_Utterance]]:
    """Group slide-free utterances into coherent ~45–90s topic segments, splitting at pauses >= 2.5s,
    discourse transitions, speaker shifts, and vocabulary shifts."""
    if len(utts) <= 3:
        return [utts]

    utt_tokens = [set(_content_words(u.text)) for u in utts]
    scores = [0.0] + [_topic_boundary_score(utts, utt_tokens, corpus_idf, i) for i in range(1, len(utts))]
    segments: list[list[_Utterance]] = []
    seg_start = 0

    idx = 1
    while idx < len(utts):
        remaining = len(utts) - idx
        seg_count = idx - seg_start
        seg_dur = max(0.0, utts[idx - 1].end_s - utts[seg_start].start_s)

        if remaining < 2 or seg_count < 2:
            idx += 1
            continue

        score = scores[idx]
        # Prefer local boundary peak when an even stronger topic transition sits immediately ahead within the 90s window
        next_dur = utts[idx].end_s - utts[seg_start].start_s
        if idx + 1 <= len(utts) - 2 and next_dur <= 88.0 and scores[idx + 1] > score + 0.35:
            idx += 1
            continue

        should_split = (
            seg_dur >= 90.0
            or (seg_dur >= 45.0 and score >= 1.15)
            or (seg_dur >= 14.0 and score >= 2.15)
            or (seg_count >= 4 and score >= 2.60)
        )
        if should_split:
            segments.append(utts[seg_start:idx])
            seg_start = idx
        idx += 1

    if seg_start < len(utts):
        tail = utts[seg_start:]
        if len(tail) == 1 and segments:
            segments[-1].append(tail[0])
        else:
            segments.append(tail)
    return segments


def _topic_boundary_score(
    utts: list[_Utterance],
    utt_tokens: list[set[str]],
    corpus_idf: dict[str, float],
    idx: int,
) -> float:
    prev_u, curr_u = utts[idx - 1], utts[idx]
    score = 0.0

    # 1. Pause length (>= 2.5s is a deliberate conversational topic pause)
    pause = max(0.0, curr_u.start_s - prev_u.end_s)
    if pause >= 2.5:
        score += min(2.4, 1.35 + (pause - 2.5) * 0.25)
    elif pause >= 1.5:
        score += 0.45

    # 2. Explicit topic transition phrase
    cleaned_lead = _LEADING_FILLER_RE.sub("", curr_u.text.strip())
    if _TRANSITION_CUE_RE.search(cleaned_lead) or _TRANSITION_CUE_RE.search(curr_u.text.strip()):
        score += 1.85

    # 3. Speaker turn change
    if prev_u.speaker and curr_u.speaker and prev_u.speaker != curr_u.speaker:
        score += 0.55

    # 4. Lexical / TF-IDF vocabulary shift across boundary window
    left_words = set().union(*utt_tokens[max(0, idx - 3) : idx])
    right_words = set().union(*utt_tokens[idx : min(len(utts), idx + 3)])
    if len(left_words) >= 3 and len(right_words) >= 3:
        shared_weight = sum(corpus_idf.get(w, 1.0) for w in (left_words & right_words))
        union_weight = sum(corpus_idf.get(w, 1.0) for w in (left_words | right_words))
        jaccard = shared_weight / max(union_weight, 1e-6)
        if jaccard < 0.15:
            score += 1.25 * (1.0 - jaccard / 0.15)

    return score


def _synthesize_topic_title(
    utts: list[_Utterance],
    corpus_idf: dict[str, float],
    topic_ordinal: int,
) -> str:
    """Distill a crisp 3–8 word topic headline stripped of conversational filler."""
    speaker_names = {u.speaker for u in utts if u.speaker}

    # 1. Check for an explicit topic introduction ("Moving on to X", "Let's discuss Y", "Regarding Z")
    for utt in utts[:3]:
        for clause in _split_clauses(utt.text):
            lead = _strip_conversational_filler(clause)
            m = _TOPIC_INTRO_CAPTURE_RE.match(lead) or _TOPIC_INTRO_CAPTURE_RE.match(clause.strip())
            if m:
                candidate = _compress_to_headline_words(m.group(1), utts, corpus_idf, speaker_names)
                if candidate:
                    return candidate

    # 2. Score substantive clauses in the chapter, favoring early lead clauses with technical codes/metrics/IDF weight
    best_clause = ""
    best_score = -1.0
    for u_idx, utt in enumerate(utts):
        for cl_idx, clause in enumerate(_split_clauses(utt.text)):
            cleaned = _strip_conversational_filler(clause)
            if not cleaned or _PHATIC_ONLY_RE.match(cleaned):
                continue
            lead_bonus = 1.35 if (u_idx == 0 and cl_idx == 0) else (1.15 if u_idx <= 1 else 1.0)
            s = _clause_salience(cleaned, corpus_idf) * lead_bonus
            if s > best_score:
                best_score = s
                best_clause = cleaned

    if best_clause:
        candidate = _compress_to_headline_words(best_clause, utts, corpus_idf, speaker_names)
        if candidate:
            return candidate

    return f"Spoken Discussion Topic {topic_ordinal}"


def _compress_to_headline_words(
    raw_phrase: str,
    utts: list[_Utterance],
    corpus_idf: dict[str, float],
    speaker_names: set[str],
) -> str:
    cleaned = _strip_conversational_filler(raw_phrase)
    cleaned = _TRANSITION_CUE_RE.sub("", cleaned).strip(" ,.:;—–-")
    cleaned = _LEADING_CLAUSE_SUBJECT_RE.sub("", cleaned).strip(" ,.:;—–-")
    # Cut subordinate relative tails so headlines stay punchy
    cleaned = re.split(r"\b(?:because|which\s+means|where\s+we|so\s+that|even\s+though|although)\b", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    tokens = [tok.strip(",.;:!?()[]{}\"'") for tok in cleaned.split()]
    tokens = [tok for tok in tokens if tok]

    # Trim leading articles/conjunctions
    while tokens and tokens[0].lower() in {"and", "but", "so", "then", "also", "that", "well"}:
        tokens.pop(0)

    if len(tokens) > 8:
        tokens = tokens[:8]
    while len(tokens) > 3 and tokens[-1].lower() in _DANGLING_TAIL_WORDS:
        tokens.pop()

    # Ensure at least 3 words when possible by enriching with top chapter domain keywords or "Overview"
    if 0 < len(tokens) < 3:
        existing_lower = {t.lower() for t in tokens}
        ranked_terms = sorted(
            {
                w for u in utts for w in _content_words(u.text)
                if w not in existing_lower and w.capitalize() not in speaker_names and len(w) >= 4
            },
            key=lambda w: corpus_idf.get(w, 1.0),
            reverse=True,
        )
        for term in ranked_terms:
            if len(tokens) >= 3:
                break
            tokens.append(term)
        if len(tokens) < 3:
            for suffix in ("Overview", "Updates", "Summary"):
                if suffix.lower() not in existing_lower and len(tokens) < 3:
                    tokens.append(suffix)

    if not tokens:
        return ""
    return _smart_title_case(tokens[:8])


def _smart_title_case(tokens: list[str]) -> str:
    out: list[str] = []
    last = len(tokens) - 1
    for i, tok in enumerate(tokens):
        # Preserve acronyms, numbers, codes, mixed-case identifiers (e.g. Radio, 4490, IEEE, 802.3, PostgreSQL, Q3, 18%)
        if any(ch.isdigit() for ch in tok) or (sum(ch.isupper() for ch in tok) >= 2) or (any(ch.isupper() for ch in tok[1:])):
            out.append(tok)
        elif 0 < i < last and tok.lower() in _TITLE_LOWER_WORDS:
            out.append(tok.lower())
        else:
            out.append(tok[:1].upper() + tok[1:].lower())
    return " ".join(out)


def _select_mmr_clauses(
    candidates: list[tuple[float, str]],
    *,
    corpus_idf: dict[str, float],
    min_bullets: int,
    max_bullets: int,
    diversity_lambda: float = 0.68,
) -> list[str]:
    """Score candidate clauses by information density + TF-IDF and select diverse bullets via MMR."""
    prepared: list[tuple[float, str, set[str], float]] = []
    seen_exact: set[str] = set()

    for ts, raw in candidates:
        trimmed = _trim_bullet(raw)
        if not trimmed:
            continue
        norm_key = " ".join(words_of(trimmed))
        if not norm_key or norm_key in seen_exact:
            continue
        seen_exact.add(norm_key)
        toks = set(_content_words(trimmed)) or set(words_of(trimmed))
        salience = _clause_salience(trimmed, corpus_idf)
        prepared.append((ts, trimmed, toks, salience))

    if not prepared:
        return []

    max_salience = max(item[3] for item in prepared) or 1.0
    target_k = min(max_bullets, len(prepared))
    selected_indices: list[int] = []

    while len(selected_indices) < target_k:
        best_idx: int | None = None
        best_mmr = -1e9

        for idx, (_, _, toks, sal) in enumerate(prepared):
            if idx in selected_indices:
                continue
            max_sim = 0.0
            redundant = False
            for sel_idx in selected_indices:
                sel_toks = prepared[sel_idx][2]
                sim = _token_similarity(toks, sel_toks)
                max_sim = max(max_sim, sim)
                smaller = min(len(toks), len(sel_toks))
                if smaller > 0 and len(toks & sel_toks) / smaller >= 0.75:
                    redundant = True
                    break
            if redundant and len(selected_indices) >= min_bullets:
                continue
            norm_sal = sal / max_salience
            penalty = max_sim * (1.35 if redundant else 1.0)
            mmr = diversity_lambda * norm_sal - (1.0 - diversity_lambda) * penalty
            if mmr > best_mmr:
                best_mmr = mmr
                best_idx = idx

        if best_idx is None:
            break
        selected_indices.append(best_idx)

    # Sort chosen bullets chronologically so the slide reads naturally from top to bottom.
    selected_indices.sort(key=lambda i: (prepared[i][0], i))
    return [prepared[i][1] for i in selected_indices]


def _clause_salience(text: str, corpus_idf: dict[str, float]) -> float:
    all_words = words_of(text)
    if not all_words:
        return 0.0
    c_words = _content_words(text)
    unique_c = set(c_words)

    # 1. Numbers / metrics / units
    metrics = _METRIC_RE.findall(text)
    metric_score = min(4.0, (2.2 + 0.85 * (len(metrics) - 1)) if metrics else 0.0)
    if not metrics and any(any(ch.isdigit() for ch in w) for w in all_words):
        metric_score = 1.2

    # 2. Technical codes / standards / acronyms
    codes = [c for c in _TECH_CODE_RE.findall(text) if c not in _COMMON_CAPITALIZED_WORDS]
    code_score = min(3.6, (2.0 + 0.75 * (len(codes) - 1)) if codes else 0.0)

    # 3. Decision / action / commitment cues
    action_hits = _ACTION_CUE_RE.findall(text)
    action_score = min(2.4, 1.55 + 0.4 * (len(action_hits) - 1)) if action_hits else 0.0

    # 4. Normalized TF-IDF content density
    idf_sum = sum(corpus_idf.get(w, 1.0) for w in unique_c)
    tfidf_score = min(3.0, idf_sum / math.sqrt(max(1, len(c_words))))

    # 5. Length sweet-spot factor (6–26 words ideal for a slide bullet)
    n_words = len(all_words)
    if n_words < 4:
        length_factor = 0.45
    elif n_words <= 26:
        length_factor = 1.0
    else:
        length_factor = 0.88

    return (0.5 + metric_score + code_score + action_score + tfidf_score) * length_factor


def _extract_action_items(
    utterances: list[_Utterance],
    visual_spans: list[_RawVisualSpan],
    corpus_idf: dict[str, float],
    *,
    limit: int = 5,
) -> list[str]:
    action_Pool: list[tuple[float, str]] = []
    fallback_pool: list[tuple[float, str]] = []

    for utt in utterances:
        who = f"{utt.speaker}: " if utt.speaker else ""
        stamp = f"[{clock(utt.start_s)}] "
        for clause in _split_clauses(utt.text):
            cleaned = _strip_conversational_filler(clause)
            if not cleaned or _PHATIC_ONLY_RE.match(cleaned):
                continue
            formatted = f"{stamp}{who}{_trim_bullet(cleaned, max_chars=110)}"
            if _ACTION_CUE_RE.search(cleaned):
                action_Pool.append((utt.start_s, formatted))
            else:
                fallback_pool.append((utt.start_s, formatted))

    if len(action_Pool) < 2:
        for vsp in visual_spans:
            stamp = f"[{clock(vsp.start_s)}] "
            for ln in _clean_slide_lines(vsp.text)[1:4]:
                if _ACTION_CUE_RE.search(ln):
                    action_Pool.append((vsp.start_s, f"{stamp}{_trim_bullet(ln, max_chars=110)}"))
                elif len(words_of(ln)) >= 3:
                    fallback_pool.append((vsp.start_s, f"{stamp}{_trim_bullet(ln, max_chars=110)}"))

    chosen = _select_mmr_clauses(
        action_Pool if action_Pool else fallback_pool,
        corpus_idf=corpus_idf,
        min_bullets=min(2, limit),
        max_bullets=limit,
        diversity_lambda=0.68,
    )
    if len(chosen) < min(3, limit) and action_Pool and fallback_pool:
        extra = _select_mmr_clauses(
            fallback_pool,
            corpus_idf=corpus_idf,
            min_bullets=1,
            max_bullets=limit - len(chosen),
            diversity_lambda=0.65,
        )
        existing_keys = {" ".join(words_of(c)) for c in chosen}
        for item in extra:
            if " ".join(words_of(item)) not in existing_keys:
                chosen.append(item)
                if len(chosen) >= limit:
                    break

    return chosen or ["[00:00] Review slide deck and recorded transcript for follow-up actions."]


def _extract_figures_and_entities_from_texts(
    timed_texts: list[tuple[float, str]],
    *,
    exclude_names: set[str],
    limit: int = 6,
) -> list[str]:
    excluded_lower = {n.lower() for n in exclude_names}
    found: list[tuple[int, float, str]] = []  # (priority, first_ts, formatted)
    seen_lower: set[str] = set()

    for ts, txt in timed_texts:
        for m in _METRIC_RE.finditer(txt):
            val = " ".join(m.group(0).split())
            key = val.lower()
            if key in seen_lower:
                continue
            seen_lower.add(key)
            ctx = _short_metric_context(txt, m.start(), m.end())
            label = f"{val} — {ctx} [{clock(ts)}]" if ctx else f"{val} [{clock(ts)}]"
            found.append((0, ts, label))

        for m in _TECH_CODE_RE.finditer(txt):
            val = " ".join(m.group(0).split()).strip(".,;:()[]{}")
            if (
                len(val) < 2
                or val in _COMMON_CAPITALIZED_WORDS
                or val.lower() in excluded_lower
                or val.lower() in _STOPWORDS
            ):
                continue
            key = val.lower()
            if key in seen_lower:
                continue
            seen_lower.add(key)
            found.append((1, ts, f"{val} (first mentioned {clock(ts)})"))

    found.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in found[:limit]]


def _short_metric_context(text: str, start_idx: int, end_idx: int) -> str:
    after = text[end_idx : end_idx + 42].strip(" ,.:;()[]{}")
    after_words = [w.strip(",.:;!?()[]{}") for w in after.split()[:4]]
    after_words = [w for w in after_words if w and w.lower() not in {"and", "or", "but", "that", "which"}]
    if len(after_words) >= 2:
        return " ".join(after_words[:3])
    before = text[max(0, start_idx - 38) : start_idx].strip(" ,.:;()[]{}")
    before_words = [w.strip(",.:;!?()[]{}") for w in before.split()[-3:]]
    before_words = [w for w in before_words if w and w.lower() not in _STOPWORDS]
    return " ".join(before_words) if before_words else ""


# --- Text & Corpus Utilities ------------------------------------------------------------------------------------------

def _build_corpus_idf(visual_spans: list[_RawVisualSpan], utterances: list[_Utterance]) -> dict[str, float]:
    docs: list[set[str]] = []
    for vsp in visual_spans:
        toks = set(_content_words(vsp.text))
        if toks:
            docs.append(toks)
    for utt in utterances:
        toks = set(_content_words(utt.text))
        if toks:
            docs.append(toks)
    n_docs = max(1, len(docs))
    df: Counter[str] = Counter()
    for doc in docs:
        df.update(doc)
    return {term: math.log((1.0 + n_docs) / (1.0 + count)) + 1.0 for term, count in df.items()}


def _content_words(text: str) -> list[str]:
    return [w for w in words_of(text) if w not in _STOPWORDS and (len(w) >= 2 or w.isdigit())]


def _token_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / math.sqrt(len(a) * len(b))


def _strip_conversational_filler(text: str) -> str:
    s = " ".join(text.split()).strip()
    for _ in range(4):
        nxt = _LEADING_FILLER_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    s = _TRAILING_FILLER_RE.sub("", s).strip()
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def _split_clauses(text: str) -> list[str]:
    flat = " ".join(text.split())
    if not flat:
        return []
    # Split on sentence-ending punctuation or semicolons while keeping decimals & codes intact (e.g., 802.3, v2.1)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])|;\s+", flat)
    return [p.strip() for p in parts if p.strip()]


def _clean_slide_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        cleaned = re.sub(r"^[\s#>*•·–—\-]+", "", raw).strip()
        if cleaned:
            lines.append(cleaned)
    return lines


def _trim_headline(text: str, *, fallback: str) -> str:
    clean = " ".join(re.sub(r"^[\s#>*•·–—\-]+", "", text).split()).strip(" .,:;")
    if not clean:
        return fallback
    if len(clean) <= 84:
        return clean
    cut = clean[:81].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…" if cut else f"{clean[:81]}…"


def _trim_bullet(text: str, *, max_chars: int = 132) -> str:
    clean = " ".join(re.sub(r"^[\s•·–—\-*]+", "", text).split()).strip(" ,;:")
    if not clean:
        return ""
    if clean[0].islower():
        clean = clean[0].upper() + clean[1:]
    if len(clean) <= max_chars:
        return clean
    cut = clean[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…" if cut else f"{clean[: max_chars - 1]}…"


def _clean_recording_title(filename: str) -> str:
    stem = Path(filename).stem if "." in filename else filename
    spaced = re.sub(r"[_]+", " ", stem)
    spaced = " ".join(spaced.split()).strip()
    return spaced or filename or "Recording Presentation"


def _format_speaker_notes(
    *,
    time_label: str,
    heading: str,
    original_notes: str,
    utterances: list[_Utterance],
) -> str:
    lines = [f"[{time_label}] {heading}"]
    if original_notes.strip():
        lines.append("")
        lines.append("Original Slide Notes:")
        for ln in original_notes.splitlines():
            if ln.strip():
                lines.append(ln.strip())
    lines.append("")
    if utterances:
        lines.append("Spoken Transcript:")
        for utt in utterances:
            who = f"{utt.speaker}: " if utt.speaker else ""
            unsure = "[unsure] " if utt.unsure else ""
            lines.append(f"[{clock(utt.start_s)}] {who}{unsure}{' '.join(utt.text.split())}")
    else:
        lines.append("Spoken Transcript: (no speech recorded during this interval)")
    return "\n".join(lines)


def _utterance_overlap(u_start: float, u_end: float, s_start: float, s_end: float) -> float:
    if u_end <= u_start:
        return 1e-6 if s_start <= u_start <= s_end else 0.0
    return max(0.0, min(u_end, s_end) - max(u_start, s_start))


def _interval_distance(u_start: float, u_end: float, s_start: float, s_end: float) -> float:
    if u_end < s_start:
        return s_start - u_end
    if u_start > s_end:
        return u_start - s_end
    return 0.0


# --- Atomic Rendering Orchestrator (.pptx & .pdf) ---------------------------------------------------------------------

def _render_deck(plan: _DeckPlan, target: Path, *, fmt: DeckFormat) -> CreatedDeckReport:
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.building.{fmt}"
    try:
        if fmt == "pptx":
            _write_pptx(plan, staged)
        else:
            _write_pdf(plan, staged)
        os.replace(staged, target)
    except SlideCreationError:
        raise
    except Exception as exc:
        raise SlideCreationError(f"failed to write {fmt} slide deck to {target}: {exc}") from exc
    finally:
        staged.unlink(missing_ok=True)

    return CreatedDeckReport(
        output_path=target,
        format=fmt,
        total_slides=len(plan.slides),
        captured_slides=plan.captured_slides,
        synthesized_slides=plan.synthesized_slides,
        size_bytes=target.stat().st_size,
        speakers=plan.speakers,
    )


# --- PowerPoint (.pptx) Renderer --------------------------------------------------------------------------------------

def _write_pptx(plan: _DeckPlan, dest: Path) -> None:
    prs = Presentation()
    prs.slide_width = Pt(PPTX_WIDTH_PT)    # 13.333" (960 pt)
    prs.slide_height = Pt(PPTX_HEIGHT_PT)  # 7.5"    (540 pt)
    prs.core_properties.title = plan.title
    prs.core_properties.author = ", ".join(plan.speakers) if plan.speakers else "ffdrive Smart Slide Creator"

    total = len(plan.slides)
    for idx, pslide in enumerate(plan.slides, start=1):
        if pslide.kind == "title":
            _render_pptx_title_slide(prs, pslide, idx, total)
        elif pslide.kind == "takeaways":
            _render_pptx_takeaways_slide(prs, pslide, plan, idx, total)
        else:
            _render_pptx_content_slide(prs, pslide, plan, idx, total)

    prs.save(str(dest))


def _render_pptx_title_slide(prs: Presentation, pslide: _PlannedSlide, idx: int, total: int) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[5])  # Title Only layout so read_deck recognizes title=True
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGB_DEEP_SLATE

    # Decorative cobalt left accent bar + dark slate overview card
    _add_pptx_rect(slide, Inches(0.0), Inches(0.0), Inches(0.14), Inches(7.5), fill=RGB_COBALT)
    _add_pptx_card(
        slide,
        Inches(0.70),
        Inches(3.02),
        Inches(11.93),
        Inches(3.70),
        fill=RGB_SLATE_DARK_CARD,
        border=RGB_SLATE_BORDER,
    )
    _add_pptx_rect(slide, Inches(0.70), Inches(3.02), Inches(0.08), Inches(3.70), fill=RGB_COBALT)

    # Bring title placeholder above background shapes
    _bring_title_to_front(slide)
    title_pt = 34.0 if len(pslide.title) <= 44 else (28.0 if len(pslide.title) <= 68 else 23.0)
    _style_pptx_title(
        slide,
        pslide.title,
        left=Inches(0.70),
        top=Inches(0.98),
        width=Inches(11.90),
        height=Inches(1.22),
        font_pt=title_pt,
        color=RGB_TEXT_ICE,
    )

    # Top cobalt badge
    badge = _add_pptx_card(slide, Inches(0.70), Inches(0.50), Inches(3.35), Inches(0.36), fill=RGB_COBALT, border=None)
    _set_shape_single_line(badge, f"{pslide.badge_kind}  ·  {pslide.time_label}", font_pt=9.5, color=RGB_WHITE, bold=True)

    # Metadata subtitle strip
    meta_box = slide.shapes.add_textbox(Inches(0.70), Inches(2.28), Inches(11.90), Inches(0.48))
    _fill_pptx_paragraphs(
        meta_box.text_frame,
        heading=None,
        bullets=[pslide.subtitle_meta],
        bullet_prefix="",
        body_pt=12.5,
        body_color=RGB_TEXT_SLATE_LT,
    )

    # Executive Overview 3-bullet panel
    ov_box = slide.shapes.add_textbox(Inches(1.02), Inches(3.18), Inches(11.38), Inches(3.38))
    _fill_pptx_paragraphs(
        ov_box.text_frame,
        heading="EXECUTIVE OVERVIEW",
        heading_pt=11.0,
        heading_color=RGB_SKY_ACCENT,
        bullets=list(pslide.bullets),
        bullet_prefix="•  ",
        body_pt=15.0 if len(pslide.bullets) <= 3 else 13.5,
        body_color=RGB_TEXT_ICE,
        space_after_pt=9.0,
    )

    # Footer
    footer_box = slide.shapes.add_textbox(Inches(0.70), Inches(6.92), Inches(11.93), Inches(0.35))
    _set_footer_line(footer_box.text_frame, f"Generated by ffdrive Smart Slide Creator  ·  Slide {idx} of {total}", RGB_TEXT_SLATE_LT)
    slide.notes_slide.notes_text_frame.text = pslide.notes


def _render_pptx_content_slide(
    prs: Presentation,
    pslide: _PlannedSlide,
    plan: _DeckPlan,
    idx: int,
    total: int,
) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGB_WHITE

    # Header band + cobalt rule
    _add_pptx_rect(slide, Inches(0.0), Inches(0.0), Inches(13.3333), Inches(1.22), fill=RGB_DEEP_SLATE)
    _add_pptx_rect(slide, Inches(0.0), Inches(1.22), Inches(13.3333), Inches(0.05), fill=RGB_COBALT)

    has_image = pslide.png_bytes is not None and pslide.image_size is not None
    has_secondary = bool(pslide.secondary_bullets)

    # Background content cards (drawn before bringing title & textboxes forward)
    if has_image:
        if has_secondary:
            _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(6.05), Inches(3.30), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
            _add_pptx_card(slide, Inches(0.60), Inches(4.92), Inches(6.05), Inches(1.92), fill=RGB_COBALT_SOFT_BG, border=RGB_COBALT_SOFT_BD)
            _add_pptx_rect(slide, Inches(0.60), Inches(4.92), Inches(0.07), Inches(1.92), fill=RGB_COBALT)
        else:
            _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(6.05), Inches(5.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
        _add_pptx_card(slide, Inches(6.88), Inches(1.48), Inches(5.85), Inches(5.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
    elif pslide.kind == "topic" and has_secondary:
        _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(8.25), Inches(5.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
        _add_pptx_rect(slide, Inches(0.60), Inches(1.48), Inches(0.07), Inches(5.36), fill=RGB_COBALT)
        _add_pptx_card(slide, Inches(9.08), Inches(1.48), Inches(3.65), Inches(5.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
    elif has_secondary:
        _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(12.13), Inches(3.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
        _add_pptx_card(slide, Inches(0.60), Inches(4.98), Inches(12.13), Inches(1.86), fill=RGB_COBALT_SOFT_BG, border=RGB_COBALT_SOFT_BD)
        _add_pptx_rect(slide, Inches(0.60), Inches(4.98), Inches(0.07), Inches(1.86), fill=RGB_COBALT)
    else:
        _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(12.13), Inches(5.36), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
        if pslide.kind == "topic":
            _add_pptx_rect(slide, Inches(0.60), Inches(1.48), Inches(0.07), Inches(5.36), fill=RGB_COBALT)

    _bring_title_to_front(slide)
    title_pt = 23.0 if len(pslide.title) <= 46 else (19.5 if len(pslide.title) <= 68 else 17.0)
    _style_pptx_title(
        slide,
        pslide.title,
        left=Inches(0.60),
        top=Inches(0.16),
        width=Inches(9.10),
        height=Inches(0.90),
        font_pt=title_pt,
        color=RGB_TEXT_ICE,
    )

    # Header timestamp & provenance pill
    pill = _add_pptx_card(slide, Inches(9.85), Inches(0.24), Inches(2.88), Inches(0.72), fill=RGB_SLATE_DARK_CARD, border=RGB_COBALT)
    _set_shape_two_lines(pill, pslide.badge_kind, pslide.time_label)

    # Foreground textboxes & optional converted PNG visual
    if has_image:
        assert pslide.png_bytes is not None and pslide.image_size is not None
        if has_secondary:
            main_tb = slide.shapes.add_textbox(Inches(0.80), Inches(1.60), Inches(5.65), Inches(3.06))
            _fill_pptx_paragraphs(
                main_tb.text_frame,
                heading="SLIDE HIGHLIGHTS",
                heading_pt=10.0,
                heading_color=RGB_COBALT,
                bullets=list(pslide.bullets),
                body_pt=_auto_body_pt(pslide.bullets, compact=True),
                body_color=RGB_TEXT_BODY,
                space_after_pt=5.5,
            )
            sec_tb = slide.shapes.add_textbox(Inches(0.82), Inches(5.02), Inches(5.63), Inches(1.72))
            _fill_pptx_paragraphs(
                sec_tb.text_frame,
                heading=pslide.secondary_title.upper(),
                heading_pt=10.0,
                heading_color=RGB_COBALT,
                bullets=list(pslide.secondary_bullets),
                body_pt=12.0,
                body_color=RGB_TEXT_DARK,
                space_after_pt=4.0,
            )
        else:
            main_tb = slide.shapes.add_textbox(Inches(0.80), Inches(1.64), Inches(5.65), Inches(5.02))
            _fill_pptx_paragraphs(
                main_tb.text_frame,
                heading="SLIDE HIGHLIGHTS",
                heading_pt=10.5,
                heading_color=RGB_COBALT,
                bullets=list(pslide.bullets),
                body_pt=_auto_body_pt(pslide.bullets, compact=False),
                body_color=RGB_TEXT_BODY,
                space_after_pt=8.0,
            )

        # Aspect-ratio-preserving PNG placement inside right visual card
        box_x, box_y, box_w, box_h = 7.04, 1.66, 5.53, 5.00
        img_w, img_h = max(1, pslide.image_size[0]), max(1, pslide.image_size[1])
        scale = min(box_w / img_w, box_h / img_h)
        disp_w, disp_h = img_w * scale, img_h * scale
        pic_x = box_x + (box_w - disp_w) / 2.0
        pic_y = box_y + (box_h - disp_h) / 2.0
        slide.shapes.add_picture(
            io.BytesIO(pslide.png_bytes),
            Inches(pic_x),
            Inches(pic_y),
            width=Inches(disp_w),
            height=Inches(disp_h),
        )
    elif pslide.kind == "topic" and has_secondary:
        main_tb = slide.shapes.add_textbox(Inches(0.86), Inches(1.64), Inches(7.80), Inches(5.02))
        _fill_pptx_paragraphs(
            main_tb.text_frame,
            heading="KEY DISCUSSION POINTS",
            heading_pt=10.5,
            heading_color=RGB_COBALT,
            bullets=list(pslide.bullets),
            body_pt=_auto_body_pt(pslide.bullets, compact=False),
            body_color=RGB_TEXT_BODY,
            space_after_pt=8.5,
        )
        sec_tb = slide.shapes.add_textbox(Inches(9.28), Inches(1.64), Inches(3.26), Inches(5.02))
        _fill_pptx_paragraphs(
            sec_tb.text_frame,
            heading=pslide.secondary_title.upper(),
            heading_pt=10.5,
            heading_color=RGB_COBALT,
            bullets=list(pslide.secondary_bullets),
            body_pt=12.5,
            body_color=RGB_TEXT_DARK,
            space_after_pt=6.5,
        )
    elif has_secondary:
        main_tb = slide.shapes.add_textbox(Inches(0.82), Inches(1.62), Inches(11.70), Inches(3.10))
        _fill_pptx_paragraphs(
            main_tb.text_frame,
            heading="SLIDE HIGHLIGHTS",
            heading_pt=10.5,
            heading_color=RGB_COBALT,
            bullets=list(pslide.bullets),
            body_pt=_auto_body_pt(pslide.bullets, compact=True),
            body_color=RGB_TEXT_BODY,
            space_after_pt=6.0,
        )
        sec_tb = slide.shapes.add_textbox(Inches(0.86), Inches(5.08), Inches(11.66), Inches(1.66))
        _fill_pptx_paragraphs(
            sec_tb.text_frame,
            heading=pslide.secondary_title.upper(),
            heading_pt=10.0,
            heading_color=RGB_COBALT,
            bullets=list(pslide.secondary_bullets),
            body_pt=12.5,
            body_color=RGB_TEXT_DARK,
            space_after_pt=4.5,
        )
    else:
        heading = "KEY DISCUSSION POINTS" if pslide.kind == "topic" else "SLIDE HIGHLIGHTS"
        main_tb = slide.shapes.add_textbox(Inches(0.86), Inches(1.64), Inches(11.66), Inches(5.02))
        _fill_pptx_paragraphs(
            main_tb.text_frame,
            heading=heading,
            heading_pt=10.5,
            heading_color=RGB_COBALT,
            bullets=list(pslide.bullets),
            body_pt=_auto_body_pt(pslide.bullets, compact=False),
            body_color=RGB_TEXT_BODY,
            space_after_pt=9.0,
        )

    footer_tb = slide.shapes.add_textbox(Inches(0.60), Inches(6.98), Inches(12.13), Inches(0.34))
    _set_footer_line(footer_tb.text_frame, f"{plan.title}  ·  Slide {idx} of {total}", RGB_TEXT_MUTED)
    slide.notes_slide.notes_text_frame.text = pslide.notes


def _render_pptx_takeaways_slide(
    prs: Presentation,
    pslide: _PlannedSlide,
    plan: _DeckPlan,
    idx: int,
    total: int,
) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGB_WHITE

    _add_pptx_rect(slide, Inches(0.0), Inches(0.0), Inches(13.3333), Inches(1.22), fill=RGB_DEEP_SLATE)
    _add_pptx_rect(slide, Inches(0.0), Inches(1.22), Inches(13.3333), Inches(0.05), fill=RGB_COBALT)

    # Left card: Action Items, Right card: Figures & Entities, Bottom card: Chapter Timeline
    _add_pptx_card(slide, Inches(0.60), Inches(1.48), Inches(6.18), Inches(3.72), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
    _add_pptx_rect(slide, Inches(0.60), Inches(1.48), Inches(0.07), Inches(3.72), fill=RGB_COBALT)
    _add_pptx_card(slide, Inches(7.00), Inches(1.48), Inches(5.73), Inches(3.72), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)
    _add_pptx_card(slide, Inches(0.60), Inches(5.36), Inches(12.13), Inches(1.48), fill=RGB_CARD_LIGHT, border=RGB_CARD_BORDER)

    _bring_title_to_front(slide)
    _style_pptx_title(
        slide,
        pslide.title,
        left=Inches(0.60),
        top=Inches(0.16),
        width=Inches(9.10),
        height=Inches(0.90),
        font_pt=23.0,
        color=RGB_TEXT_ICE,
    )

    pill = _add_pptx_card(slide, Inches(9.85), Inches(0.24), Inches(2.88), Inches(0.72), fill=RGB_SLATE_DARK_CARD, border=RGB_COBALT)
    _set_shape_two_lines(pill, pslide.badge_kind, pslide.time_label)

    left_tb = slide.shapes.add_textbox(Inches(0.84), Inches(1.62), Inches(5.76), Inches(3.46))
    _fill_pptx_paragraphs(
        left_tb.text_frame,
        heading="KEY DECISIONS & ACTION ITEMS",
        heading_pt=10.5,
        heading_color=RGB_COBALT,
        bullets=list(pslide.bullets),
        body_pt=_auto_body_pt(pslide.bullets, compact=True),
        body_color=RGB_TEXT_BODY,
        space_after_pt=5.5,
    )

    right_tb = slide.shapes.add_textbox(Inches(7.20), Inches(1.62), Inches(5.34), Inches(3.46))
    _fill_pptx_paragraphs(
        right_tb.text_frame,
        heading=pslide.secondary_title.upper(),
        heading_pt=10.5,
        heading_color=RGB_COBALT,
        bullets=list(pslide.secondary_bullets),
        body_pt=12.5,
        body_color=RGB_TEXT_DARK,
        space_after_pt=5.5,
    )

    timeline_line = "   ·   ".join(pslide.timeline_items) if pslide.timeline_items else f"[00:00–{clock(plan.duration_s)}] {plan.title}"
    bottom_tb = slide.shapes.add_textbox(Inches(0.82), Inches(5.46), Inches(11.70), Inches(1.28))
    _fill_pptx_paragraphs(
        bottom_tb.text_frame,
        heading="CHAPTER TIMELINE",
        heading_pt=10.0,
        heading_color=RGB_COBALT,
        bullets=[timeline_line],
        bullet_prefix="",
        body_pt=11.5,
        body_color=RGB_TEXT_BODY,
        space_after_pt=3.0,
    )

    footer_tb = slide.shapes.add_textbox(Inches(0.60), Inches(6.98), Inches(12.13), Inches(0.34))
    _set_footer_line(footer_tb.text_frame, f"{plan.title}  ·  Slide {idx} of {total}", RGB_TEXT_MUTED)
    slide.notes_slide.notes_text_frame.text = pslide.notes


def _add_pptx_rect(slide, left, top, width, height, *, fill: RGBColor):
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height)
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.fill.background()
    return shape


def _add_pptx_card(slide, left, top, width, height, *, fill: RGBColor, border: RGBColor | None):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
    if shape.adjustments:
        shape.adjustments[0] = 0.022
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    if border is not None:
        shape.line.color.rgb = border
        shape.line.width = Pt(1.0)
    else:
        shape.line.fill.background()
    return shape


def _bring_title_to_front(slide) -> None:
    title_shape = slide.shapes.title
    if title_shape is not None:
        slide.shapes._spTree.append(title_shape._element)


def _style_pptx_title(
    slide,
    text: str,
    *,
    left,
    top,
    width,
    height,
    font_pt: float,
    color: RGBColor,
) -> None:
    title_shape = slide.shapes.title
    title_shape.left = left
    title_shape.top = top
    title_shape.width = width
    title_shape.height = height
    tf = title_shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.LEFT
    run = p.add_run()
    run.text = text
    run.font.name = FONT_FAMILY
    run.font.size = Pt(font_pt)
    run.font.bold = True
    run.font.color.rgb = color


def _set_shape_single_line(shape, text: str, *, font_pt: float, color: RGBColor, bold: bool) -> None:
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = text
    r.font.name = FONT_FAMILY
    r.font.size = Pt(font_pt)
    r.font.bold = bold
    r.font.color.rgb = color


def _set_shape_two_lines(shape, line1: str, line2: str) -> None:
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE

    p1 = tf.paragraphs[0]
    p1.alignment = PP_ALIGN.CENTER
    r1 = p1.add_run()
    r1.text = line1
    r1.font.name = FONT_FAMILY
    r1.font.size = Pt(9.0)
    r1.font.bold = True
    r1.font.color.rgb = RGB_SKY_ACCENT

    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    r2 = p2.add_run()
    r2.text = line2
    r2.font.name = FONT_FAMILY
    r2.font.size = Pt(10.0)
    r2.font.bold = False
    r2.font.color.rgb = RGB_TEXT_ICE


def _fill_pptx_paragraphs(
    tf,
    *,
    heading: str | None,
    heading_pt: float = 10.5,
    heading_color: RGBColor = RGB_COBALT,
    bullets: list[str],
    bullet_prefix: str = "•  ",
    body_pt: float = 14.5,
    body_color: RGBColor = RGB_TEXT_BODY,
    space_after_pt: float = 7.0,
) -> None:
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = Pt(4)
    tf.margin_right = Pt(4)
    tf.margin_top = Pt(2)
    tf.margin_bottom = Pt(2)

    first_used = False
    if heading:
        p0 = tf.paragraphs[0]
        first_used = True
        p0.space_after = Pt(6.0)
        rh = p0.add_run()
        rh.text = heading
        rh.font.name = FONT_FAMILY
        rh.font.size = Pt(heading_pt)
        rh.font.bold = True
        rh.font.color.rgb = heading_color

    for item in bullets:
        p = tf.add_paragraph() if first_used else tf.paragraphs[0]
        first_used = True
        p.space_after = Pt(space_after_pt)
        p.line_spacing = 1.18
        r = p.add_run()
        r.text = f"{bullet_prefix}{item}" if bullet_prefix else item
        r.font.name = FONT_FAMILY
        r.font.size = Pt(body_pt)
        r.font.bold = False
        r.font.color.rgb = body_color


def _set_footer_line(tf, text: str, color: RGBColor) -> None:
    tf.clear()
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    r = p.add_run()
    r.text = text
    r.font.name = FONT_FAMILY
    r.font.size = Pt(9.5)
    r.font.color.rgb = color


def _auto_body_pt(bullets: tuple[str, ...], *, compact: bool) -> float:
    total_chars = sum(len(b) for b in bullets)
    count = len(bullets)
    if compact:
        if count >= 4 or total_chars > 320:
            return 11.5
        if count >= 3 or total_chars > 210:
            return 12.5
        return 13.5
    if count >= 5 or total_chars > 460:
        return 13.0
    if count >= 4 or total_chars > 320:
        return 14.5
    return 16.0


# --- Vector PDF (1280x720 pt) Renderer --------------------------------------------------------------------------------

def _write_pdf(plan: _DeckPlan, dest: Path) -> None:
    import pymupdf

    c_deep_slate = (15 / 255, 23 / 255, 42 / 255)
    c_dark_card = (30 / 255, 41 / 255, 59 / 255)
    c_dark_border = (51 / 255, 65 / 255, 85 / 255)
    c_cobalt = (37 / 255, 99 / 255, 235 / 255)
    c_cobalt_bg = (239 / 255, 246 / 255, 255 / 255)
    c_cobalt_bd = (191 / 255, 219 / 255, 254 / 255)
    c_card_light = (248 / 255, 250 / 255, 252 / 255)
    c_card_border = (226 / 255, 232 / 255, 240 / 255)
    c_white = (1.0, 1.0, 1.0)

    total = len(plan.slides)
    toc: list[list[int | str]] = []

    with pymupdf.open() as doc:
        doc.set_metadata({
            "title": plan.title,
            "author": ", ".join(plan.speakers) if plan.speakers else "ffdrive Smart Slide Creator",
            "creator": "ffdrive Smart Slide Creator",
        })

        for idx, pslide in enumerate(plan.slides, start=1):
            page = doc.new_page(width=PDF_WIDTH_PT, height=PDF_HEIGHT_PT)
            toc.append([1, pslide.title, idx])

            if pslide.kind == "title":
                page.draw_rect(pymupdf.Rect(0, 0, PDF_WIDTH_PT, PDF_HEIGHT_PT), color=None, fill=c_deep_slate)
                page.draw_rect(pymupdf.Rect(0, 0, 14, PDF_HEIGHT_PT), color=None, fill=c_cobalt)
                page.draw_rect(pymupdf.Rect(68, 48, 396, 84), color=None, fill=c_cobalt, radius=0.12)
                _pdf_html(
                    page,
                    (74, 54, 390, 80),
                    f"<div style='font-family:sans-serif;font-size:10.5pt;font-weight:bold;color:#ffffff;text-align:center;'>"
                    f"{_esc(pslide.badge_kind)} &middot; {_esc(pslide.time_label)}</div>",
                )
                _pdf_html(
                    page,
                    (68, 98, 1212, 216),
                    f"<div style='font-family:sans-serif;font-size:34pt;font-weight:bold;color:#f8fafc;line-height:1.15;'>"
                    f"{_esc(pslide.title)}</div>",
                )
                _pdf_html(
                    page,
                    (68, 222, 1212, 268),
                    f"<div style='font-family:sans-serif;font-size:13pt;color:#94a3b8;'>"
                    f"{_esc(pslide.subtitle_meta)}</div>",
                )
                page.draw_rect(pymupdf.Rect(68, 290, 1212, 646), color=c_dark_border, fill=c_dark_card, width=1.0)
                page.draw_rect(pymupdf.Rect(68, 290, 76, 646), color=None, fill=c_cobalt)
                _pdf_card_html(
                    page,
                    (98, 308, 1188, 630),
                    heading="EXECUTIVE OVERVIEW",
                    heading_hex="#60a5fa",
                    bullets=pslide.bullets,
                    body_hex="#f8fafc",
                    body_pt=16,
                )
                _pdf_footer(page, f"Generated by ffdrive Smart Slide Creator  ·  Slide {idx} of {total}", "#94a3b8")
                continue

            # Content & Takeaways slides: crisp white canvas + deep slate header + #F8FAFC cards
            page.draw_rect(pymupdf.Rect(0, 0, PDF_WIDTH_PT, PDF_HEIGHT_PT), color=None, fill=c_white)
            page.draw_rect(pymupdf.Rect(0, 0, PDF_WIDTH_PT, 117), color=None, fill=c_deep_slate)
            page.draw_rect(pymupdf.Rect(0, 117, PDF_WIDTH_PT, 122), color=None, fill=c_cobalt)

            _pdf_html(
                page,
                (58, 18, 926, 104),
                f"<div style='font-family:sans-serif;font-size:24pt;font-weight:bold;color:#f8fafc;line-height:1.18;'>"
                f"{_esc(pslide.title)}</div>",
            )
            page.draw_rect(pymupdf.Rect(946, 24, 1222, 93), color=c_cobalt, fill=c_dark_card, width=1.0)
            _pdf_html(
                page,
                (952, 30, 1216, 89),
                f"<div style='font-family:sans-serif;text-align:center;line-height:1.3;'>"
                f"<span style='font-size:9.5pt;font-weight:bold;color:#60a5fa;'>{_esc(pslide.badge_kind)}</span><br/>"
                f"<span style='font-size:10.5pt;color:#f8fafc;'>{_esc(pslide.time_label)}</span></div>",
            )

            if pslide.kind == "takeaways":
                page.draw_rect(pymupdf.Rect(58, 142, 650, 500), color=c_card_border, fill=c_card_light, width=1.0)
                page.draw_rect(pymupdf.Rect(58, 142, 65, 500), color=None, fill=c_cobalt)
                _pdf_card_html(
                    page,
                    (80, 156, 634, 486),
                    heading="KEY DECISIONS & ACTION ITEMS",
                    heading_hex="#2563eb",
                    bullets=pslide.bullets,
                    body_hex="#1e293b",
                    body_pt=13.5,
                )

                page.draw_rect(pymupdf.Rect(672, 142, 1222, 500), color=c_card_border, fill=c_card_light, width=1.0)
                _pdf_card_html(
                    page,
                    (690, 156, 1206, 486),
                    heading=pslide.secondary_title.upper(),
                    heading_hex="#2563eb",
                    bullets=pslide.secondary_bullets,
                    body_hex="#0f172a",
                    body_pt=13.5,
                )

                page.draw_rect(pymupdf.Rect(58, 516, 1222, 656), color=c_card_border, fill=c_card_light, width=1.0)
                tl_text = "   ·   ".join(pslide.timeline_items) if pslide.timeline_items else pslide.time_label
                _pdf_html(
                    page,
                    (76, 528, 1206, 646),
                    f"<div style='font-family:sans-serif;'>"
                    f"<div style='font-size:10.5pt;font-weight:bold;color:#2563eb;margin-bottom:6pt;'>CHAPTER TIMELINE</div>"
                    f"<div style='font-size:12pt;color:#1e293b;line-height:1.35;'>{_esc(tl_text)}</div></div>",
                )
                _pdf_footer(page, f"{plan.title}  ·  Slide {idx} of {total}", "#64748b")
                continue

            has_image = pslide.png_bytes is not None
            has_secondary = bool(pslide.secondary_bullets)

            if has_image:
                assert pslide.png_bytes is not None
                if has_secondary:
                    page.draw_rect(pymupdf.Rect(58, 142, 638, 458), color=c_card_border, fill=c_card_light, width=1.0)
                    _pdf_card_html(
                        page,
                        (76, 156, 622, 446),
                        heading="SLIDE HIGHLIGHTS",
                        heading_hex="#2563eb",
                        bullets=pslide.bullets,
                        body_hex="#1e293b",
                        body_pt=14,
                    )
                    page.draw_rect(pymupdf.Rect(58, 472, 638, 656), color=c_cobalt_bd, fill=c_cobalt_bg, width=1.0)
                    page.draw_rect(pymupdf.Rect(58, 472, 65, 656), color=None, fill=c_cobalt)
                    _pdf_card_html(
                        page,
                        (80, 484, 622, 646),
                        heading=pslide.secondary_title.upper(),
                        heading_hex="#2563eb",
                        bullets=pslide.secondary_bullets,
                        body_hex="#0f172a",
                        body_pt=12.5,
                    )
                else:
                    page.draw_rect(pymupdf.Rect(58, 142, 638, 656), color=c_card_border, fill=c_card_light, width=1.0)
                    _pdf_card_html(
                        page,
                        (76, 158, 622, 642),
                        heading="SLIDE HIGHLIGHTS",
                        heading_hex="#2563eb",
                        bullets=pslide.bullets,
                        body_hex="#1e293b",
                        body_pt=15.5,
                    )
                page.draw_rect(pymupdf.Rect(660, 142, 1222, 656), color=c_card_border, fill=c_card_light, width=1.0)
                page.insert_image(pymupdf.Rect(676, 158, 1206, 640), stream=pslide.png_bytes, keep_proportion=True)
            elif pslide.kind == "topic" and has_secondary:
                page.draw_rect(pymupdf.Rect(58, 142, 850, 656), color=c_card_border, fill=c_card_light, width=1.0)
                page.draw_rect(pymupdf.Rect(58, 142, 65, 656), color=None, fill=c_cobalt)
                _pdf_card_html(
                    page,
                    (82, 158, 832, 642),
                    heading="KEY DISCUSSION POINTS",
                    heading_hex="#2563eb",
                    bullets=pslide.bullets,
                    body_hex="#1e293b",
                    body_pt=15.5,
                )
                page.draw_rect(pymupdf.Rect(872, 142, 1222, 656), color=c_card_border, fill=c_card_light, width=1.0)
                _pdf_card_html(
                    page,
                    (890, 158, 1206, 642),
                    heading=pslide.secondary_title.upper(),
                    heading_hex="#2563eb",
                    bullets=pslide.secondary_bullets,
                    body_hex="#0f172a",
                    body_pt=13.5,
                )
            elif has_secondary:
                page.draw_rect(pymupdf.Rect(58, 142, 1222, 464), color=c_card_border, fill=c_card_light, width=1.0)
                _pdf_card_html(
                    page,
                    (78, 156, 1204, 450),
                    heading="SLIDE HIGHLIGHTS",
                    heading_hex="#2563eb",
                    bullets=pslide.bullets,
                    body_hex="#1e293b",
                    body_pt=15,
                )
                page.draw_rect(pymupdf.Rect(58, 478, 1222, 656), color=c_cobalt_bd, fill=c_cobalt_bg, width=1.0)
                page.draw_rect(pymupdf.Rect(58, 478, 65, 656), color=None, fill=c_cobalt)
                _pdf_card_html(
                    page,
                    (82, 490, 1204, 644),
                    heading=pslide.secondary_title.upper(),
                    heading_hex="#2563eb",
                    bullets=pslide.secondary_bullets,
                    body_hex="#0f172a",
                    body_pt=13,
                )
            else:
                page.draw_rect(pymupdf.Rect(58, 142, 1222, 656), color=c_card_border, fill=c_card_light, width=1.0)
                if pslide.kind == "topic":
                    page.draw_rect(pymupdf.Rect(58, 142, 65, 656), color=None, fill=c_cobalt)
                heading = "KEY DISCUSSION POINTS" if pslide.kind == "topic" else "SLIDE HIGHLIGHTS"
                _pdf_card_html(
                    page,
                    (82, 158, 1204, 642),
                    heading=heading,
                    heading_hex="#2563eb",
                    bullets=pslide.bullets,
                    body_hex="#1e293b",
                    body_pt=16,
                )

            _pdf_footer(page, f"{plan.title}  ·  Slide {idx} of {total}", "#64748b")

        doc.set_toc(toc)
        doc.subset_fonts()
        doc.save(str(dest), garbage=3, deflate=True)


def _pdf_card_html(
    page,
    rect_coords: tuple[float, float, float, float],
    *,
    heading: str,
    heading_hex: str,
    bullets: tuple[str, ...],
    body_hex: str,
    body_pt: float,
) -> None:
    items = "".join(
        f"<div style='margin-bottom:7pt;line-height:1.32;'>&bull;&nbsp;&nbsp;{_esc(b)}</div>"
        for b in bullets
    )
    markup = (
        f"<div style='font-family:sans-serif;'>"
        f"<div style='font-size:10.5pt;font-weight:bold;color:{heading_hex};margin-bottom:8pt;'>{_esc(heading)}</div>"
        f"<div style='font-size:{body_pt}pt;color:{body_hex};'>{items}</div>"
        f"</div>"
    )
    _pdf_html(page, rect_coords, markup)


def _pdf_footer(page, text: str, color_hex: str) -> None:
    _pdf_html(
        page,
        (58, 672, 1222, 704),
        f"<div style='font-family:sans-serif;font-size:10pt;color:{color_hex};text-align:right;'>{_esc(text)}</div>",
    )


def _pdf_html(page, rect_coords: tuple[float, float, float, float], markup: str) -> None:
    import pymupdf

    page.insert_htmlbox(pymupdf.Rect(*rect_coords), markup, scale_low=0.35)


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


# --- Catalogue, Manifest & Image Conversion Helpers -------------------------------------------------------------------

def _validate_format(fmt: str) -> None:
    if fmt not in ("pptx", "pdf"):
        raise SlideCreationError(f"unsupported slide deck format {fmt!r}; expected 'pptx' or 'pdf'")


def _read_manifest(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _catalogue_duration(catalogue: Catalogue, recording_id: int, manifest: dict | None) -> float | None:
    if manifest is not None and (manifest.get("source") or {}).get("duration_s") is not None:
        return float(manifest["source"]["duration_s"])
    for entry in catalogue.last_run_log(recording_id):
        if entry.event == "file" and isinstance(entry.data, dict) and entry.data.get("duration_s") is not None:
            return float(entry.data["duration_s"])
    return None


def _safe_slide_picture(catalogue: Catalogue, slide_id: int, data_dir: Path) -> Path | None:
    try:
        return slide_picture(catalogue, slide_id, data_dir)
    except Exception:
        return None


def _load_image_as_png(path: Path) -> tuple[bytes, tuple[int, int]] | None:
    """Convert any PIL-readable image (including `.webp`) into in-memory PNG bytes so `python-pptx`
    and `pymupdf` can embed it cleanly without temp files or `UnrecognizedImageError`."""
    if not path.is_file():
        return None
    try:
        with Image.open(path) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[3])
                rgb = canvas
            else:
                rgb = raw.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue(), rgb.size
    except Exception:
        return None


def _manifest_slide_page(slide_entry: dict) -> int | None:
    for key in PAGE_KEYS.values():
        ref = slide_entry.get(key)
        if isinstance(ref, dict) and isinstance(ref.get("page"), int):
            return int(ref["page"])
    return None


def _load_manifest_slide_png(slide_entry: dict, base_dir: Path) -> tuple[bytes, tuple[int, int]] | None:
    rel = slide_entry.get("image")
    if isinstance(rel, str):
        cand = (base_dir / rel).resolve()
        if cand.is_relative_to(base_dir) and cand.is_file():
            loaded = _load_image_as_png(cand)
            if loaded is not None:
                return loaded
    pdf_ref = slide_entry.get("pdf")
    if isinstance(pdf_ref, dict) and isinstance(pdf_ref.get("path"), str) and isinstance(pdf_ref.get("page"), int):
        pdf_path = Path(pdf_ref["path"])
        page_no = int(pdf_ref["page"])
        if pdf_path.is_file() and page_no >= 1:
            return _render_pdf_page_png(pdf_path, page_no)
    return None


def _render_pdf_page_png(pdf_path: Path, page_no: int) -> tuple[bytes, tuple[int, int]] | None:
    import pymupdf

    try:
        with pymupdf.open(pdf_path) as doc:
            if page_no < 1 or page_no > doc.page_count:
                return None
            page = doc[page_no - 1]
            zoom = 960.0 / max(1.0, page.rect.width)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            return pix.tobytes("png"), (pix.width, pix.height)
    except Exception:
        return None
