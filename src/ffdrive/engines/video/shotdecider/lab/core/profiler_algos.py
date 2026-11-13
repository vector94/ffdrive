"""Orthogonal Stage 2 Execution Plan & Semantic Intent Engine:
- Zero 5-way archetype tug-of-war between CV and LLM;
- Automatic silent/music short-circuit (`speech_coverage < 5%` -> skips LLM, emits `ABSTAIN` + OCR catalog);
- Qualitative telemetry tags + On-Screen OCR Lexicon grounding (fixes ASR homophones without prompt leakage);
- 4-level SemanticIntent (`KNOWLEDGE_SPEC`, `VISUAL_DEMO`, `NARRATIVE_CHAT`, `SETUP_FILLER`) + sanity gate.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from ffdrive.engines.video.shotdecider.lab.contracts.schemas import (
    AudioEvidence,
    ChapterPlan,
    ExecutionDirectives,
    ExecutionPlan,
    SemanticIntent,
    SemanticSourceKind,
    TemporalMotionMode,
    VisualPreviewSummary,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ALNUM_CLEAN_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")
_FACTUAL_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?(?:%|x|X|年|倍|GB|MB|TB|ms|fps|Hz|W|RPM|dB)?\b")
_ASCII_TERM_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9.+-]{1,22}\b")

_GENERIC_STOP_ANCHORS = frozenset({
    "game", "games", "gameplay", "video", "slide", "slides", "screen", "thing", "things",
    "feature", "features", "change", "changes", "direction", "way", "part", "time", "people",
    "story", "fun", "good", "bad", "new", "old", "problem", "problems", "solution", "impact",
    "release", "success", "origins", "origin", "introduction", "summary", "overview", "b-roll",
    "animation", "storytelling", "conclusion", "use", "to", "easy", "type", "else", "in half",
    "视频", "画面", "内容", "东西", "时候", "大家", "我们", "这个", "那个", "问题", "情况",
})


@dataclass(frozen=True, slots=True)
class TimelineBucketInput:
    bucket_id: int
    start_s: float
    end_s: float
    transcript: str
    stillness_ratio: float
    panning_ratio: float
    graphic_score: float
    text_salience: float
    on_screen_terms: tuple[str, ...]


def should_invoke_semantic_llm(aud: AudioEvidence) -> bool:
    """Short-circuit LLM when video has <5% speech or zero spoken utterances."""
    return aud.stats.speech_coverage >= 0.05 and len(aud.utterances) >= 1


def build_timeline_buckets(
    vis: VisualPreviewSummary,
    aud: AudioEvidence,
    *,
    max_buckets: int = 14,
) -> list[TimelineBucketInput]:
    dur = max(1.0, aud.duration_s)
    bucket_len = max(14.0, dur / float(max_buckets))
    n_buckets = max(1, int(np.ceil(dur / bucket_len)))
    buckets: list[TimelineBucketInput] = []

    for idx in range(n_buckets):
        t0 = round(idx * bucket_len, 2)
        t1 = round(dur if idx == n_buckets - 1 else min(dur, (idx + 1) * bucket_len), 2)
        if t1 <= t0:
            continue

        utt_texts = [
            u.text.strip()
            for u in aud.utterances
            if min(t1, u.end_s) - max(t0, u.start_s) > 0.25
        ]
        joined = " ".join(utt_texts).strip()
        if len(joined) > 600:
            joined = joined[:597] + "..."

        ov_wins = [w for w in vis.windows if min(t1, w.end_s) - max(t0, w.start_s) > 0.5]
        st_r = float(np.mean([w.stillness_ratio for w in ov_wins])) if ov_wins else 0.0
        pn_r = float(np.mean([w.panning_ratio for w in ov_wins])) if ov_wins else 0.0
        gr_r = float(np.mean([w.graphic_score for w in ov_wins])) if ov_wins else 0.0
        tx_r = float(np.max([w.text_salience for w in ov_wins])) if ov_wins else 0.0

        terms: list[str] = []
        for w in ov_wins:
            for tm in w.on_screen_terms:
                if tm not in terms:
                    terms.append(tm)

        buckets.append(
            TimelineBucketInput(
                bucket_id=idx + 1,
                start_s=t0,
                end_s=t1,
                transcript=joined,
                stillness_ratio=round(st_r, 3),
                panning_ratio=round(pn_r, 3),
                graphic_score=round(gr_r, 3),
                text_salience=round(tx_r, 3),
                on_screen_terms=tuple(terms[:8]),
            )
        )
    return buckets


def _qualitative_bucket_tag(b: TimelineBucketInput) -> str:
    if b.panning_ratio >= 0.25:
        mot = "PANNING_SCROLL"
    elif b.stillness_ratio >= 0.45:
        mot = "STILL_CANVAS"
    elif b.stillness_ratio >= 0.12:
        mot = "MIXED_CUTS"
    else:
        mot = "CONTINUOUS_MOTION"

    if b.graphic_score >= 0.45 or b.text_salience >= 0.45:
        vis_tag = "STRONG_SLIDE_OR_CHART"
    elif b.graphic_score >= 0.18 or b.text_salience >= 0.18:
        vis_tag = "MODERATE_GRAPHIC"
    else:
        vis_tag = "CAMERA_ONLY_NO_SLIDE"

    ocr_part = f" | SCREEN_OCR={list(b.on_screen_terms)}" if b.on_screen_terms else ""
    return f"[{mot} | {vis_tag}{ocr_part}]"


def build_llama_execution_prompts(
    vis: VisualPreviewSummary,
    aud: AudioEvidence,
    buckets: Sequence[TimelineBucketInput],
) -> tuple[str, str]:
    """Construct orthogonal Channel-C semantic prompt without concrete domain example words that could leak."""
    is_zh = aud.language.lower().startswith("zh")
    lang_rule = (
        "LANGUAGE RULE: The transcript is in CHINESE (`zh`). Write `summary`, `planning_notes`, every `topic`, "
        "and `visual_anchors` strictly in CHINESE (keep exact ASCII model names/acronyms/numbers present in this video as-is; "
        "NEVER translate Chinese nouns into generic English words)."
        if is_zh
        else f"LANGUAGE RULE: Write `summary`, `planning_notes`, `topic`, and `visual_anchors` in `{aud.language}`."
    )

    system_prompt = (
        "You are the Semantic Chapter & Intent Planner for an industrial multimodal screenshot engine.\n"
        "You do NOT guess video genres. Instead, classify what the speaker is doing in EVERY timeline bucket.\n"
        f"{lang_rule}\n"
        "Output strictly valid JSON matching this schema:\n"
        "{\n"
        '  "summary": "concise 1-sentence content summary",\n'
        '  "planning_notes": "1-2 sentences noting where structured knowledge/demos appear vs pure chatter/storytelling",\n'
        '  "chapters": [\n'
        "    {\n"
        '      "bucket_id": int (MUST cover every bucket_id 1..N in ascending order),\n'
        '      "topic": "specific, non-repetitive chapter title reflecting this exact bucket (3-8 words)",\n'
        '      "intent": one of ["knowledge_spec", "visual_demo", "narrative_chat", "setup_filler"],\n'
        '      "visual_anchors": ["up to 4 exact technical terms, product models, or numbers from THIS bucket"]\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "STRICT INTENT DEFINITIONS:\n"
        "- `knowledge_spec`: Explaining technical architecture, code, data benchmarks, specs, or lecture slides.\n"
        "- `visual_demo`: Explicitly showcasing physical hardware, live product/UI interaction, running code output, or visual icons.\n"
        "- `narrative_chat`: Telling a historical/gaming anecdote over B-roll, or two people debating/interviewing on camera WITHOUT slides.\n"
        "- `setup_filler`: Pre-class slide flipping before starting lecture, mic checks, stage jokes, applause, or generic intro/outro.\n"
        "GROUNDING RULES:\n"
        "- NEVER invent external terms not present in `Spoken`, `SCREEN_OCR`, or `GLOBAL_SCREEN_LEXICON`.\n"
        "- Speech-to-text sometimes mishears technical acronyms; if `SCREEN_OCR` shows the exact visual spelling of a phonetic match in `Spoken`, prefer the `SCREEN_OCR` spelling.\n"
        "- Never repeat identical `topic` titles across adjacent chapters."
    )

    human_tag = (
        "DOMINANT_ON_CAMERA_SPEAKERS"
        if vis.human_area_mean >= 0.22
        else ("OCCASIONAL_SPEAKER" if vis.human_area_mean >= 0.04 else "NO_ON_CAMERA_PERSON")
    )
    lex_str = ", ".join(vis.on_screen_lexicon[:28]) if vis.on_screen_lexicon else "(none)"

    bucket_lines = "\n".join(
        f"Bucket #{b.bucket_id} [{b.start_s:.1f}s-{b.end_s:.1f}s] {_qualitative_bucket_tag(b)}\n"
        f"  Spoken: {b.transcript or '(silence / music / applause)'}"
        for b in buckets
    )

    user_prompt = (
        f"=== GLOBAL CONTEXT ===\n"
        f"- Duration: {aud.duration_s:.1f}s | Language: {aud.language} | Motion Mode: {vis.motion_mode.value}\n"
        f"- Visual Carrier Windows: {vis.visual_carrier_window_ratio:.0%} | Speaker Presence: {human_tag} ({vis.human_area_mean:.1%})\n"
        f"- GLOBAL_SCREEN_LEXICON (verified OCR words seen on screen): [{lex_str}]\n\n"
        f"=== TIMELINE BUCKETS (1..{len(buckets)}) ===\n"
        f"{bucket_lines}\n"
    )
    return system_prompt, user_prompt


def _canonicalize_with_ocr_lexicon(term: str, lexicon: Sequence[str]) -> str:
    """Snap ASR homophone misspellings (including short 3-4 char acronyms like SCD->etcd, QProxy->kube-proxy) to screen OCR."""
    if not lexicon:
        return term
    t_clean = _ALNUM_CLEAN_RE.sub("", term.lower())
    if len(t_clean) < 3:
        return term

    best_match = term
    best_ratio = 0.0
    min_thresh = 0.56 if len(t_clean) <= 4 else 0.72

    for cand in lexicon:
        c_clean = _ALNUM_CLEAN_RE.sub("", cand.lower())
        if len(c_clean) < 3 or abs(len(c_clean) - len(t_clean)) > 4:
            continue
        if c_clean == t_clean:
            return cand
        ratio = SequenceMatcher(None, t_clean, c_clean).ratio()
        # Require shared suffix/stem for short 3-4 char words so unrelated short words never collide
        if len(t_clean) <= 4 and c_clean[-2:] != t_clean[-2:]:
            continue
        if ratio >= min_thresh and ratio > best_ratio:
            best_ratio = ratio
            best_match = cand
    return best_match


def _is_grounded_in_evidence(
    kw: str,
    transcript_clean: str,
    lexicon_cleans: Sequence[str],
) -> bool:
    """Verify every anchor originates from the bucket transcript or the video's OCR lexicon."""
    k_clean = _ALNUM_CLEAN_RE.sub("", kw.lower())
    if not k_clean:
        return False
    if k_clean in transcript_clean:
        return True
    if any(k_clean in lc or lc in k_clean for lc in lexicon_cleans if len(lc) >= 3):
        return True
    # Check multi-word phrase token overlap against transcript
    parts = [p for p in re.split(r"\s+", kw.lower()) if len(p) >= 3]
    if parts and all(_ALNUM_CLEAN_RE.sub("", p) in transcript_clean for p in parts):
        return True
    return False


def _ground_visual_anchors(
    raw_anchors: Sequence[Any],
    bucket: TimelineBucketInput,
    global_lexicon: Sequence[str],
    language: str,
) -> tuple[str, ...]:
    is_zh = language.lower().startswith("zh")
    combined_lex = list(dict.fromkeys([*bucket.on_screen_terms, *global_lexicon]))
    lex_cleans = [_ALNUM_CLEAN_RE.sub("", x.lower()) for x in combined_lex]
    transcript_clean = _ALNUM_CLEAN_RE.sub("", bucket.transcript.lower())

    anchors: list[str] = []
    for item in raw_anchors:
        kw = str(item).strip()
        if not kw or len(kw) > 32:
            continue
        kw = _canonicalize_with_ocr_lexicon(kw, combined_lex)
        kw_low = kw.lower()
        if kw_low in _GENERIC_STOP_ANCHORS:
            continue
        if not _is_grounded_in_evidence(kw, transcript_clean, lex_cleans):
            continue
        if is_zh and not _CJK_CHAR_RE.search(kw) and _ALNUM_CLEAN_RE.sub("", kw_low) not in transcript_clean and _ALNUM_CLEAN_RE.sub("", kw_low) not in lex_cleans:
            continue
        if kw not in anchors:
            anchors.append(kw)

    for scr_term in bucket.on_screen_terms:
        if len(scr_term) >= 3 and scr_term.lower() not in _GENERIC_STOP_ANCHORS and scr_term not in anchors and len(anchors) < 5:
            anchors.append(scr_term)

    for num_m in _FACTUAL_NUM_RE.findall(bucket.transcript):
        if num_m not in anchors and len(anchors) < 5:
            anchors.append(num_m)
    for acr_m in _ASCII_TERM_RE.findall(bucket.transcript):
        if (acr_m.isupper() or any(c.isupper() for c in acr_m[1:]) or is_zh) and acr_m.lower() not in _GENERIC_STOP_ANCHORS:
            canon = _canonicalize_with_ocr_lexicon(acr_m, combined_lex)
            if canon not in anchors and len(anchors) < 5:
                anchors.append(canon)

    return tuple(anchors[:5])


def assemble_execution_plan(
    *,
    video_hash: str,
    workspace_key: str,
    vis: VisualPreviewSummary,
    aud: AudioEvidence,
    buckets: Sequence[TimelineBucketInput],
    llm_json: Mapping[str, Any] | None,
    semantic_source: SemanticSourceKind,
) -> ExecutionPlan:
    chapters: list[ChapterPlan] = []

    if semantic_source != "llm_grounded" or llm_json is None:
        for b in buckets:
            if b.on_screen_terms:
                topic = " / ".join(b.on_screen_terms[:3])
            elif vis.visual_carrier_window_ratio >= 0.25:
                topic = "Visual slide / catalog segment"
            else:
                topic = "Non-speech camera / music segment"

            chapters.append(
                ChapterPlan(
                    chapter_id=b.bucket_id,
                    start_s=b.start_s,
                    end_s=b.end_s,
                    topic=topic[:64],
                    intent=SemanticIntent.ABSTAIN,
                    visual_anchors=b.on_screen_terms[:5],
                    on_screen_terms=b.on_screen_terms,
                )
            )

        if vis.visual_carrier_window_ratio >= 0.25:
            sample_lex = ", ".join(vis.on_screen_lexicon[:6])
            summary = f"Non-speech visual presentation/catalog ({vis.motion_mode.value}); key terms: {sample_lex or 'graphic cards'}."
            notes = "Speech <5%; LLM intentionally abstained. Stage 3/4 will run pure-visual novelty & structure gating."
        else:
            summary = "Non-speech camera / music montage with no structured presentation slides."
            notes = "Speech <5% and near-zero slide/text carrier; LLM abstained and visual gates will suppress non-slide shots."
        dominant_intent = SemanticIntent.ABSTAIN
    else:
        valid_intents = {i.value: i for i in SemanticIntent if i is not SemanticIntent.ABSTAIN}
        by_id: dict[int, Mapping[str, Any]] = {}
        raw_list: list[Mapping[str, Any]] = []

        raw_chaps = llm_json.get("chapters") or []
        if isinstance(raw_chaps, list):
            for entry in raw_chaps:
                if isinstance(entry, Mapping):
                    raw_list.append(entry)
                    bid = entry.get("bucket_id")
                    if isinstance(bid, int):
                        by_id[bid] = entry

        for idx, b in enumerate(buckets):
            matched = by_id.get(b.bucket_id) or (raw_list[idx] if idx < len(raw_list) else {})
            raw_topic = str(matched.get("topic") or "").strip()
            if not raw_topic:
                raw_topic = b.transcript[:36] + ("..." if len(b.transcript) > 36 else "") or "Interlude"

            intent_str = str(matched.get("intent") or "narrative_chat").strip().lower()
            intent = valid_intents.get(intent_str, SemanticIntent.NARRATIVE_CHAT)

            no_visual_slide = (b.graphic_score < 0.18) and (b.text_salience < 0.10) and (b.stillness_ratio < 0.12)
            if intent is SemanticIntent.KNOWLEDGE_SPEC and no_visual_slide:
                if vis.human_area_mean >= 0.22 or vis.hygiene.mask_subtitle_band or vis.visual_carrier_window_ratio < 0.15:
                    intent = SemanticIntent.NARRATIVE_CHAT

            if not b.transcript and b.text_salience < 0.12 and b.graphic_score < 0.18:
                intent = SemanticIntent.SETUP_FILLER

            anchors = _ground_visual_anchors(
                matched.get("visual_anchors") or (),
                b,
                vis.on_screen_lexicon,
                aud.language,
            )

            chapters.append(
                ChapterPlan(
                    chapter_id=b.bucket_id,
                    start_s=b.start_s,
                    end_s=b.end_s,
                    topic=raw_topic[:68],
                    intent=intent,
                    visual_anchors=anchors,
                    on_screen_terms=b.on_screen_terms,
                )
            )

        summary = str(llm_json.get("summary") or "").strip()
        notes = str(llm_json.get("planning_notes") or "").strip()
        counts = Counter(c.intent for c in chapters)
        dominant_intent = counts.most_common(1)[0][0] if counts else SemanticIntent.NARRATIVE_CHAT

    # ffdrive: every plan without the LLM's chapters is judged by the picture alone, as its notes say. The original
    # set this only for silent videos, so a talk with speech and no LLM had ABSTAIN chapters that nothing accepted.
    non_speech_mode = semantic_source != "llm_grounded"
    enable_panning = vis.motion_mode is TemporalMotionMode.COHERENT_PANNING or vis.coherent_panning_ratio >= 0.18
    enable_demo_rescue = any(c.intent is SemanticIntent.VISUAL_DEMO for c in chapters) or len(aud.deictic_cues) > 0

    if vis.motion_mode is TemporalMotionMode.STATIC_DOMINANT:
        min_dwell = 1.80
    elif vis.motion_mode is TemporalMotionMode.INTERMITTENT_SWITCH:
        min_dwell = 1.20
    else:
        min_dwell = 1.50

    directives = ExecutionDirectives(
        motion_mode=vis.motion_mode,
        enable_plateau_detector=True,
        enable_panning_stride_detector=enable_panning,
        enable_semantic_demo_rescue=enable_demo_rescue,
        min_plateau_dwell_s=min_dwell,
        panning_stride_fraction=0.65,
        global_non_speech_mode=non_speech_mode,
    )

    return ExecutionPlan(
        video_hash=video_hash,
        workspace_key=workspace_key,
        duration_s=aud.duration_s,
        language=aud.language,
        visual=vis,
        semantic_source=semantic_source,
        dominant_intent=dominant_intent,
        summary=summary,
        planning_notes=notes,
        chapters=tuple(chapters),
        directives=directives,
    )