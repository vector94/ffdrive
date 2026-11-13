"""Bounded multimodal VLM client over Ollama's `/api/chat` with structured JSON schemas."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import re
from typing import Any, Literal

import cv2
import httpx
import numpy as np

from ffdrive.engines.video.saffron import AgenticConfig

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)

INSPECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["slide", "speaker", "broll", "blank"]},
        "keep": {"type": "boolean"},
        "visible_text": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["kind", "keep", "visible_text", "reason"],
}

TRANSITION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["merge_into_later", "keep_both"]},
        "reason": {"type": "string"},
    },
    "required": ["decision", "reason"],
}


@dataclass(frozen=True)
class FrameInspection:
    """Multimodal VLM judgment of a single candidate frame."""

    kind: Literal["slide", "speaker", "broll", "blank"]
    keep: bool
    visible_text: str
    reason: str


@dataclass(frozen=True)
class TransitionVerdict:
    """Multimodal VLM judgment of an adjacent `(earlier, later)` frame pair."""

    decision: Literal["merge_into_later", "keep_both"]
    reason: str


def vlm_ready(url: str, model: str, *, timeout_s: float = 2.0) -> bool:
    """Whether Ollama at `url` answers and has `model` installed."""
    wanted = model.strip()
    if not wanted:
        return False
    try:
        reply = httpx.get(f"{url.rstrip('/')}/api/tags", timeout=timeout_s)
        if reply.status_code != 200:
            return False
        names = {str(m.get("name", "")) for m in reply.json().get("models", [])}
    except (httpx.HTTPError, ValueError, OSError):
        return False
    return wanted in names or f"{wanted}:latest" in names


def encode_frame_jpeg(image_bgr: np.ndarray, *, max_side: int = 768, quality: int = 85) -> str:
    """Resize `image_bgr` preserving aspect ratio to `<= max_side` and return base64 JPEG."""
    h, w = image_bgr.shape[:2]
    long_side = max(h, w)
    if long_side > max_side:
        scale = max_side / float(long_side)
        resized = cv2.resize(
            image_bgr,
            (max(16, round(w * scale)), max(16, round(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        resized = image_bgr
    ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("failed to JPEG-encode frame for VLM inspection")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def stitch_transition_pair(earlier_bgr: np.ndarray, later_bgr: np.ndarray, *, target_h: int = 360) -> np.ndarray:
    """Create a labeled `[EARLIER | LATER]` comparison strip for single-image VLM projectors."""

    def _fit(img: np.ndarray, label: str) -> np.ndarray:
        h, w = img.shape[:2]
        scale = target_h / float(max(1, h))
        panel = cv2.resize(img, (max(64, round(w * scale)), target_h), interpolation=cv2.INTER_AREA)
        banner = np.full((28, panel.shape[1], 3), 28, dtype=np.uint8)
        cv2.putText(banner, label, (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (240, 240, 240), 1, cv2.LINE_AA)
        return np.vstack([banner, panel])

    left = _fit(earlier_bgr, "EARLIER")
    right = _fit(later_bgr, "LATER")
    divider = np.full((left.shape[0], 8, 3), 210, dtype=np.uint8)
    return np.hstack([left, divider, right])


class OllamaVlmAgent:
    """Bounded vision-language inspector enforcing `max_vlm_calls`."""

    def __init__(self, config: AgenticConfig, *, timeout_s: float = 90.0) -> None:
        self.config = config
        self.timeout_s = timeout_s
        self.calls_used = 0
        self._disabled_on_error = False

    @property
    def budget_remaining(self) -> int:
        if not self.config.use_vlm or self._disabled_on_error:
            return 0
        return max(0, self.config.max_vlm_calls - self.calls_used)

    def inspect_frame(self, image_bgr: np.ndarray, *, spoken: str, purpose: str) -> FrameInspection | None:
        """Classify one candidate frame and transcribe visible text/diagram labels."""
        if self.budget_remaining <= 0 or image_bgr.size == 0:
            return None
        speech_note = f'Spoken around this moment: "{spoken[:420]}"' if spoken else "No spoken transcript at this moment."
        prompt = (
            f"Inspect this recording frame ({purpose}). {speech_note}\n"
            "1. Set kind to 'slide' for slides, diagrams, flowcharts, code, terminals, tables or whiteboards; "
            "'speaker' for a webcam/presenter view with no slide; 'broll' for purely decorative stock footage or "
            "meaningless transition graphics; 'blank' for empty/loading screens.\n"
            "2. Set keep=true only if a reader of the talk notes needs this frame (substantive slide, diagram, chart, "
            "code or table).\n"
            "3. Set visible_text to all readable titles, labels, numbers, code and diagram arrows (e.g. 'Prompt -> LLM').\n"
            "4. Give a concise 1-sentence reason."
        )
        raw = self._ask_vision(prompt, encode_frame_jpeg(image_bgr), INSPECT_SCHEMA, max_tokens=260)
        if raw is None:
            return None
        kind = str(raw.get("kind", "slide")).strip().lower()
        if kind not in ("slide", "speaker", "broll", "blank"):
            kind = "slide"
        keep = bool(raw.get("keep", kind == "slide"))
        if kind in ("broll", "blank"):
            keep = False
        return FrameInspection(
            kind=kind,  # type: ignore[arg-type]
            keep=keep,
            visible_text=str(raw.get("visible_text", "")).strip(),
            reason=str(raw.get("reason", "")).strip() or "judged by vision model",
        )

    def compare_transition(
        self, earlier_bgr: np.ndarray, later_bgr: np.ndarray, *, spoken: str
    ) -> TransitionVerdict | None:
        """Judge whether `EARLIER` is just an incomplete build step of `LATER` or a distinct explained state."""
        if self.budget_remaining <= 0 or earlier_bgr.size == 0 or later_bgr.size == 0:
            return None
        speech_note = f'Spoken across this transition: "{spoken[:420]}"' if spoken else "No spoken transcript."
        prompt = (
            f"EARLIER (left) is followed immediately by LATER (right). {speech_note}\n"
            "Choose 'merge_into_later' if EARLIER is merely an unfinished progressive build step whose information is "
            "completely preserved and better shown in LATER.\n"
            "Choose 'keep_both' if LATER shifts highlight/focus to a different item, replaces content, zooms to a "
            "different view, or illustrates a separate point explained by the speaker."
        )
        strip = stitch_transition_pair(earlier_bgr, later_bgr)
        raw = self._ask_vision(prompt, encode_frame_jpeg(strip, max_side=960), TRANSITION_SCHEMA, max_tokens=160)
        if raw is None:
            return None
        dec = str(raw.get("decision", "keep_both")).strip().lower()
        if dec not in ("merge_into_later", "keep_both"):
            dec = "keep_both"
        return TransitionVerdict(
            decision=dec,  # type: ignore[arg-type]
            reason=str(raw.get("reason", "")).strip() or "compared by vision model",
        )

    def _ask_vision(
        self, prompt: str, image_b64: str, schema: dict[str, Any], *, max_tokens: int
    ) -> dict[str, Any] | None:
        self.calls_used += 1
        payload: dict[str, Any] = {
            "model": self.config.vlm_model,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": 0.0, "num_predict": max_tokens},
            "messages": [{"role": "user", "content": prompt, "images": [image_b64]}],
        }
        try:
            reply = httpx.post(f"{self.config.ollama_url}/api/chat", json=payload, timeout=self.timeout_s)
            if reply.status_code != 200:
                self._disabled_on_error = True
                return None
            content = str(reply.json().get("message", {}).get("content", "")).strip()
            return _parse_json_object(content)
        except (httpx.HTTPError, ValueError, KeyError, OSError):
            self._disabled_on_error = True
            return None


def _parse_json_object(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = _JSON_BLOCK_RE.search(text)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
