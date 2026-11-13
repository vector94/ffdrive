"""Immutable data transfer objects (DTOs) across all 4 pipeline stages and export bundles."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


# ============================================================================
# Low-level AI Operator Outputs (Strictly frozen for utils/ai/)
# ============================================================================

@dataclass(frozen=True, slots=True)
class RawWordToken:
    word: str
    start_s: float
    end_s: float
    probability: float


@dataclass(frozen=True, slots=True)
class RawWhisperSegment:
    start_s: float
    end_s: float
    text: str
    avg_logprob: float
    no_speech_prob: float
    compression_ratio: float
    words: tuple[RawWordToken, ...]


@dataclass(frozen=True, slots=True)
class RawWhisperResult:
    language: str
    language_probability: float
    duration_s: float
    segments: tuple[RawWhisperSegment, ...]


@dataclass(frozen=True, slots=True)
class OcrTextBox:
    text: str
    confidence: float
    norm_box: tuple[float, float, float, float]
    pixel_box: tuple[int, int, int, int]


# ============================================================================
# Media & Subtitle I/O Contracts (Strictly frozen for utils/io/)
# ============================================================================

@dataclass(frozen=True, slots=True)
class SubtitleTrackInfo:
    stream_index: int
    codec_name: str
    language: str | None = None
    title: str | None = None


@dataclass(frozen=True, slots=True)
class MediaMetadata:
    file_path: str
    file_size_bytes: int
    fast_hash: str
    workspace_key: str
    duration_s: float
    width: int
    height: int
    fps: float
    has_video: bool
    has_audio: bool
    subtitle_tracks: tuple[SubtitleTrackInfo, ...] = ()


@dataclass(frozen=True, slots=True)
class RawSubtitleCue:
    start_s: float
    end_s: float
    text: str


# ============================================================================
# Stage 1: Audio & Acoustic Intelligence Contracts (Frozen for 01_audio_evidence.json)
# ============================================================================

class AcousticState(StrEnum):
    CLEAN_SPEECH = "clean_speech"
    BGM_SPEECH = "bgm_speech"
    PURE_BGM_OR_APPLAUSE = "pure_bgm_or_applause"
    SILENCE = "silence"


@dataclass(frozen=True, slots=True)
class AcousticSpan:
    state: AcousticState
    start_s: float
    end_s: float
    mean_rms_dbfs: float
    vocal_band_ratio: float


@dataclass(frozen=True, slots=True)
class Utterance:
    id: int
    start_s: float
    end_s: float
    text: str
    words: tuple[RawWordToken, ...] = ()
    low_confidence: bool = False


@dataclass(frozen=True, slots=True)
class DeicticCue:
    time_s: float
    utterance_id: int
    matched_phrase: str
    snippet: str


@dataclass(frozen=True, slots=True)
class AudioStats:
    speech_coverage: float
    bgm_speech_coverage: float
    bgm_only_coverage: float
    silence_coverage: float
    tokens_per_minute: float
    total_utterances: int
    pause_count: int
    deictic_cue_count: int


AudioSourceKind = Literal["subtitle_external", "subtitle_embedded", "whisper", "ffdrive_transcript", "no_audio"]


@dataclass(frozen=True, slots=True)
class AudioEvidence:
    video_hash: str
    workspace_key: str
    source_kind: AudioSourceKind
    language: str
    duration_s: float
    utterances: tuple[Utterance, ...]
    prosodic_pauses_s: tuple[float, ...]
    deictic_cues: tuple[DeicticCue, ...]
    acoustic_spans: tuple[AcousticSpan, ...]
    stats: AudioStats


# ============================================================================
# Stage 2: Orthogonal Execution Plan Contracts (02_execution_plan.json)
# ============================================================================

class TemporalMotionMode(StrEnum):
    STATIC_DOMINANT = "static_dominant"
    INTERMITTENT_SWITCH = "intermittent_switch"
    COHERENT_PANNING = "coherent_panning"
    CONTINUOUS_ACTION = "continuous_action"


class SemanticIntent(StrEnum):
    KNOWLEDGE_SPEC = "knowledge_spec"
    VISUAL_DEMO = "visual_demo"
    NARRATIVE_CHAT = "narrative_chat"
    SETUP_FILLER = "setup_filler"
    ABSTAIN = "abstain"


SemanticSourceKind = Literal["llm_grounded", "abstain_non_speech", "disabled_no_llm"]


@dataclass(frozen=True, slots=True)
class StratifiedProbeObservation:
    time_s: float
    is_uniform: bool
    ocr_boxes: tuple[OcrTextBox, ...]
    human_area_ratio: float


@dataclass(frozen=True, slots=True)
class SpatialHygieneMask:
    active_canvas_norm: tuple[float, float, float, float]
    active_canvas_area_ratio: float
    lock_slide_box: bool
    locked_slide_box_norm: tuple[float, float, float, float] | None
    ui_box_persistence: float
    mask_subtitle_band: bool
    subtitle_band_y_norm: tuple[float, float] | None
    subtitle_flicker_score: float
    corner_watermarks_norm: tuple[tuple[float, float, float, float], ...]


@dataclass(frozen=True, slots=True)
class VisualWindowTelemetry:
    start_s: float
    end_s: float
    motion_mode: TemporalMotionMode
    stillness_ratio: float
    panning_ratio: float
    cuts_per_min: float
    graphic_score: float
    text_salience: float
    has_visual_carrier: bool
    on_screen_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VisualPreviewSummary:
    sampled_stream_frames: int
    uniform_probes: int
    peak_probes: int
    aspect_ratio: float
    stillness_ratio: float
    coherent_panning_ratio: float
    panning_screens_per_min: float
    cuts_per_minute: float
    graphic_structure_score: float
    slide_text_salience: float
    visual_carrier_window_ratio: float
    human_area_mean: float
    human_area_std: float
    motion_mode: TemporalMotionMode
    hygiene: SpatialHygieneMask
    on_screen_lexicon: tuple[str, ...] = ()
    windows: tuple[VisualWindowTelemetry, ...] = ()


@dataclass(frozen=True, slots=True)
class ChapterPlan:
    chapter_id: int
    start_s: float
    end_s: float
    topic: str
    intent: SemanticIntent
    visual_anchors: tuple[str, ...] = ()
    on_screen_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionDirectives:
    motion_mode: TemporalMotionMode
    enable_plateau_detector: bool
    enable_panning_stride_detector: bool
    enable_semantic_demo_rescue: bool
    min_plateau_dwell_s: float
    panning_stride_fraction: float
    global_non_speech_mode: bool


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    video_hash: str
    workspace_key: str
    duration_s: float
    language: str
    visual: VisualPreviewSummary
    semantic_source: SemanticSourceKind
    dominant_intent: SemanticIntent
    summary: str
    planning_notes: str
    chapters: tuple[ChapterPlan, ...]
    directives: ExecutionDirectives


# ============================================================================
# Stage 3 & Stage 4 Contracts (03_candidates.json & 04_decision_manifest.json)
# ============================================================================

class ProposalTriggerKind(StrEnum):
    VISUAL_PLATEAU = "visual_plateau"
    PANNING_STRIDE = "panning_stride"
    SEMANTIC_DEMO_CUE = "semantic_demo_cue"
    HYBRID_ALIGNED = "hybrid_aligned"


@dataclass(frozen=True, slots=True)
class CandidateMoment:
    candidate_id: int
    trigger: ProposalTriggerKind
    window_start_s: float
    window_end_s: float
    best_frame_s: float
    sharpness_score: float
    human_occlusion_ratio: float
    stability_score: float
    chapter_id: int
    chapter_intent: SemanticIntent


@dataclass(frozen=True, slots=True)
class CandidateSet:
    video_hash: str
    workspace_key: str
    candidates: tuple[CandidateMoment, ...]


class ApprovalGateMode(StrEnum):
    NON_SPEECH_VISUAL = "non_speech_visual"
    ACTIVE_SPEECH_FUSED = "active_speech_fused"
    SILENCE_CARRYOVER = "silence_carryover"
    PURE_BGM_STRICT = "pure_bgm_strict"


class ScreenshotVerdict(StrEnum):
    ACCEPTED = "accepted"
    SUBSUMED_BY_LATER = "subsumed_by_later"
    DEDUP_CROSS_VIEW = "dedup_cross_view"
    REJECTED_FILLER = "rejected_filler"
    REJECTED_LOW_EVIDENCE = "rejected_low_evidence"


@dataclass(frozen=True, slots=True)
class EvaluatedCandidate:
    candidate_id: int
    time_s: float
    gate_mode: ApprovalGateMode
    verdict: ScreenshotVerdict
    total_score: float
    visual_carrier_score: float
    semantic_support_score: float
    anchor_corroboration_score: float
    novel_token_ratio: float
    penalty_score: float
    matched_anchors: tuple[str, ...]
    ocr_snippet: str
    subsumed_by_id: int | None
    saved_image_path: str | None
    audit_reason: str
    ocr_full_text: str = ""
    subsumed_candidate_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class DecisionManifest:
    video_hash: str
    workspace_key: str
    accepted_count: int
    evaluated_candidates: tuple[EvaluatedCandidate, ...]
    schema_version: int = 1


# ============================================================================
# Export Bundle & Slide-Text Pairing Contracts (`screenshot_descriptions.json` & CSVs)
# ============================================================================

@dataclass(frozen=True, slots=True)
class SlideScoreBreakdown:
    total: float
    visual_carrier: float
    semantic_support: float
    anchor_corroboration: float
    novel_token_ratio: float
    penalty: float


@dataclass(frozen=True, slots=True)
class SlideDescription:
    """Paired multimodal record for a single accepted screenshot inside `screenshot_descriptions.json`."""
    slide_index: int
    candidate_id: int
    image_filename: str
    image_rel_path: str
    capture_time_s: float
    capture_clock: str
    coverage_start_s: float
    coverage_end_s: float
    coverage_clock: str
    chapter_id: int
    chapter_topic: str
    chapter_intent: str
    spoken_transcript: str
    ocr_full_text: str
    matched_anchors: tuple[str, ...]
    trigger_kind: str
    gate_mode: str
    scores: SlideScoreBreakdown
    subsumed_steps_count: int
    subsumed_candidate_ids: tuple[int, ...]
    audit_reason: str


@dataclass(frozen=True, slots=True)
class RejectedCandidateAudit:
    """Lightweight audit record for rejected/subsumed/deduplicated candidates."""
    candidate_id: int
    time_s: float
    time_clock: str
    verdict: str
    total_score: float
    subsumed_by_id: int | None
    ocr_snippet: str
    audit_reason: str


@dataclass(frozen=True, slots=True)
class VideoSlideManifest:
    """Root JSON contract serialized to `<video_folder>/screenshot_descriptions.json`."""
    schema_version: str
    video_index: int
    video_filename: str
    video_folder: str
    video_description: str
    duration_s: float
    duration_clock: str
    resolution: str
    fps: float
    language: str
    motion_mode: str
    semantic_source: str
    dominant_intent: str
    video_summary: str
    planning_notes: str
    candidates_count: int
    accepted_count: int
    slides: tuple[SlideDescription, ...]
    rejected_audit: tuple[RejectedCandidateAudit, ...]


@dataclass(frozen=True, slots=True)
class VideoParameterRow:
    """Unified tabular schema for `<video_folder>/parameters.csv` and `shared/overall_parameters.csv`."""
    video_idx: int
    filename: str
    video_folder: str
    description: str
    duration_s: float
    dur_clock: str
    resolution: str
    fps: float
    language: str
    speech_coverage_pct: str
    tokens_per_min: float
    active_canvas: str
    lock_slide_box: bool
    locked_slide_box: str
    mask_subtitle_band: bool
    subtitle_band_y: str
    corner_watermarks: int
    graphic_score: float
    slide_text_salience: float
    carrier_window_pct: str
    human_area_pct: str
    stillness_pct: str
    panning_pct: str
    cuts_per_min: float
    motion_mode: str
    min_plateau_dwell_s: float
    panning_stride_fraction: float
    semantic_source: str
    dominant_intent: str
    candidates_in: int
    accepted_shots: int
    shots_per_min: float
    subsumed_count: int
    deduped_count: int
    rejected_filler_count: int
    rejected_low_count: int
    elapsed_s: float


@dataclass(frozen=True, slots=True)
class BatchRunSummary:
    """Metadata saved to `shared/run_meta.json` and indexed by `benchmarking_results/index.html`."""
    run_id: str
    created_at: str
    input_dir: str
    run_dir: str
    total_videos: int
    succeeded_videos: int
    failed_videos: int
    total_duration_s: float
    total_candidates: int
    total_accepted: int
    total_elapsed_s: float