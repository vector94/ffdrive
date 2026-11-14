"""Today's knowledge-graph extractor, running locally in Ollama with GBNF JSON-Schema decoding.

Defaults to `gemma4:e4b-it-qat` (the same model ffdrive uses to write answers) so Ollama keeps a
single generative model warm in memory instead of swapping models on a laptop.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

import httpx

from ffdrive.core.number_lock import RELATION_KINDS, THING_KINDS, RelationKind, ThingKind
from ffdrive.engines.extractor.interface import (
    EntityCandidate,
    ExtractionResult,
    Extractor,
    ExtractorUnavailable,
    RelationCandidate,
)

EXTRACT_MODEL = "gemma4:e4b-it-qat"
EXTRACT_TIMEOUT_S = 90.0
STATUS_TIMEOUT_S = 2.0

# Flat, $ref-free JSON Schema so Ollama's GBNF grammar decoder constrains generation reliably.
EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": list(THING_KINDS)},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "kind", "aliases"],
            },
        },
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source_name": {"type": "string"},
                    "target_name": {"type": "string"},
                    "relation_kind": {"type": "string", "enum": list(RELATION_KINDS)},
                    "evidence_quote": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "required": ["source_name", "target_name", "relation_kind", "evidence_quote", "confidence"],
            },
        },
    },
    "required": ["entities", "relations"],
}

SYSTEM_PROMPT = """You are a strict industrial knowledge-graph information extractor.
Extract ONLY explicitly stated entities, technical topics, and concrete relations from the snippet.

Allowed entity `kind`:
- `product`: Complete device, equipment, or product model (e.g., "Radio 4490")
- `part`: Hardware component, chip, module, or material (e.g., "Chip X9", "PA-20")
- `person`: Specific engineer, owner, or speaker name (e.g., "Alice", "Anna")
- `project`: Project name or program codename (e.g., "Project Aurora")
- `doc_code`: Specification, drawing, or standard code (e.g., "DOC-2024-01")
- `topic`: Technical issue, fault, test subject, or design topic (e.g., "PA thermal throttling")

Allowed `relation_kind` (strict direction `source_name -> target_name`):
1. `has_part`: Whole product/module (`source_name`) contains sub-module/part (`target_name`).
2. `depends_on`: Entity/topic (`source_name`) depends on tech/part/topic (`target_name`).
3. `affects`: Fault/change/topic (`source_name`) impacts product/part/project (`target_name`).
4. `owned_by`: Product/project/topic (`source_name`) is led by a `person` (`target_name`).
5. `documented_in`: Entity/topic (`source_name`) is specified in a `doc_code` (`target_name`).

Anti-Hallucination Rules:
- NEVER link two entities merely because they appear in the same sentence or meeting.
- NEVER link a `person` with `has_part`, `depends_on`, or `affects`.
- `evidence_quote` MUST be an EXACT verbatim sentence copied directly from the input text,
  containing both `source_name` and `target_name` as they appear in the text.
- Preserve exact model numbers in `name` (never confuse 4490 with 4480).
  Put alternative names mentioned in the text into `aliases`.
- If no clear relation exists, return `"relations": []`.
"""


def create(options: dict) -> Extractor:
    return OllamaExtractor(
        model=options.get("model", EXTRACT_MODEL),
        url=options.get("url"),
        num_ctx=int(options.get("num_ctx", 4096)),
    )


def ollama_url() -> str:
    return os.environ.get("FFDRIVE_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def parse_extraction_payload(raw_data: str | dict[str, Any]) -> ExtractionResult:
    """Parse LLM JSON item-by-item so one malformed or truncated item never poisons a batch."""
    if isinstance(raw_data, str):
        try:
            obj = json.loads(raw_data)
        except json.JSONDecodeError:
            return ExtractionResult(dropped_entities=1)
    else:
        obj = raw_data

    if not isinstance(obj, dict):
        return ExtractionResult()

    entities: list[EntityCandidate] = []
    dropped_entities = 0
    raw_entities = obj.get("entities")
    if isinstance(raw_entities, list):
        for item in raw_entities:
            cand = _parse_entity(item)
            if cand is None:
                dropped_entities += 1
            else:
                entities.append(cand)

    relations: list[RelationCandidate] = []
    dropped_relations = 0
    raw_relations = obj.get("relations")
    if isinstance(raw_relations, list):
        for item in raw_relations:
            rel = _parse_relation(item)
            if rel is None:
                dropped_relations += 1
            else:
                relations.append(rel)

    return ExtractionResult(
        entities=entities,
        relations=relations,
        dropped_entities=dropped_entities,
        dropped_relations=dropped_relations,
    )


def _parse_entity(item: Any) -> EntityCandidate | None:
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    kind = item.get("kind")
    aliases = item.get("aliases", [])
    if not isinstance(name, str) or not name.strip():
        return None
    if kind not in THING_KINDS or not isinstance(aliases, list):
        return None
    clean_aliases = tuple(a.strip() for a in aliases if isinstance(a, str) and a.strip())
    return EntityCandidate(name=name.strip(), kind=kind, aliases=clean_aliases)  # type: ignore[arg-type]


def _parse_relation(item: Any) -> RelationCandidate | None:
    if not isinstance(item, dict):
        return None
    src = item.get("source_name")
    tgt = item.get("target_name")
    rel_kind = item.get("relation_kind")
    quote = item.get("evidence_quote")
    conf = item.get("confidence", 0.8)
    if not (isinstance(src, str) and src.strip() and isinstance(tgt, str) and tgt.strip()):
        return None
    if rel_kind not in RELATION_KINDS:
        return None
    if not isinstance(quote, str) or len(quote.strip()) < 4:
        return None
    if not isinstance(conf, (int, float)) or isinstance(conf, bool):
        return None
    f_conf = float(conf)
    if not (0.0 < f_conf <= 1.0):
        return None
    return RelationCandidate(
        source_name=src.strip(),
        target_name=tgt.strip(),
        relation_kind=rel_kind,  # type: ignore[arg-type]
        evidence_quote=quote.strip(),
        confidence=f_conf,
    )


class OllamaExtractor:
    def __init__(
        self,
        model: str = EXTRACT_MODEL,
        url: str | None = None,
        num_ctx: int = 4096,
        num_predict: int = 1024,
        keep_alive: str = "30m",
    ):
        self.model = model
        self._url = url
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.keep_alive = keep_alive

    @property
    def base_url(self) -> str:
        return (self._url or ollama_url()).rstrip("/")

    def status(self) -> tuple[bool, str]:
        try:
            reply = httpx.get(f"{self.base_url}/api/tags", timeout=STATUS_TIMEOUT_S)
            installed = {m.get("name") for m in reply.json().get("models", [])} if reply.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            installed = None
        if installed is None:
            return False, f"Extractor is not available: start Ollama (ollama serve), then ollama pull {self.model}."
        if self.model not in installed:
            return False, f"Extractor is not available: ollama pull {self.model}."
        return True, "Extractor is available."

    def extract(self, text: str, exact_codes: Sequence[str] = ()) -> ExtractionResult:
        cleaned = text.strip()
        if not cleaned:
            return ExtractionResult()

        code_hint = f"\nKnown exact codes in this snippet: [{', '.join(exact_codes)}]\n" if exact_codes else ""
        user_prompt = f'{code_hint}Text snippet:\n"""\n{cleaned}\n"""'
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "format": EXTRACTION_JSON_SCHEMA,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0.0, "num_ctx": self.num_ctx, "num_predict": self.num_predict},
        }
        try:
            reply = httpx.post(f"{self.base_url}/api/chat", timeout=EXTRACT_TIMEOUT_S, json=payload)
        except httpx.HTTPError:
            raise ExtractorUnavailable(
                f"Extractor is not available: start Ollama (ollama serve), then ollama pull {self.model}."
            ) from None
        if reply.status_code == 404:
            raise ExtractorUnavailable(f"Extractor is not available: ollama pull {self.model}.")
        if reply.status_code != 200:
            raise ExtractorUnavailable(f"The extractor model failed ({reply.status_code}): {reply.text[:200]}")

        try:
            content = reply.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ExtractorUnavailable(f"Invalid chat response from {self.model}") from exc
        if not isinstance(content, str):
            raise ExtractorUnavailable(f"Invalid chat content from {self.model}")
        return parse_extraction_payload(content)
