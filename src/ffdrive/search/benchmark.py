"""The test questions: how well search and answers do, per kind of question (design §6.2).

Each question is a JSON line: `id`, `category` (single_file, number_trap, forward_chain, backward_chain,
superseded_trap, unanswerable), `question`, `gold` (the names or SHA-256 of the files that answer it) and
`expect_nothing_found`. A hit counts when its content is one of the gold files' contents.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from dataclasses import dataclass
from pathlib import Path

from ffdrive.search.ask import answer_question
from ffdrive.core.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import Embedder
from ffdrive.engines.answers.interface import AnswersUnavailable, DecisionModel, Writer
from ffdrive.engines.search_index.interface import SearchIndex

_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class CategoryScore:
    questions: int
    recall_at_10: float | None  # a gold file among the first ten hits; None when no question has gold files
    mrr_at_10: float | None  # one over the rank of the first gold hit
    citation_precision: float | None  # the share of citations that point at a gold file
    nothing_found_correct: float  # "nothing found" said exactly when expected
    median_ms: float


@dataclass(frozen=True)
class BenchmarkReport:
    categories: dict[str, CategoryScore]
    overall: CategoryScore


def run_benchmark(catalogue: Catalogue, index: SearchIndex, embedder: Embedder | None, questions: Path, *,
                  decision: DecisionModel, writer: Writer,
                  principals: frozenset[str] = frozenset({"*"})) -> BenchmarkReport:
    rows = [json.loads(line) for line in Path(questions).read_text(encoding="utf-8").splitlines() if line.strip()]
    scored: list[tuple[str, float | None, float | None, float | None, bool, float]] = []
    for row in rows:
        gold = _gold_contents(catalogue, row.get("gold", []))
        started = time.monotonic()
        answer = answer_question(catalogue, index, embedder, row["question"], principals=principals,
                                 decision=decision, writer=writer, actor="benchmark")
        ms = (time.monotonic() - started) * 1000
        if answer.status == "passages":  # the models are not answering: scores would look valid and mean nothing
            raise AnswersUnavailable(answer.message or "Answers are not available.")
        ranks = [rank for rank, hit in enumerate(answer.hits[:10], start=1) if hit.content_id in gold]
        content_of = {hit.piece_id: hit.content_id for hit in answer.hits}
        cited = [content_of.get(c.piece_id) in gold for c in answer.citations]
        scored.append((row["category"],
                       (1.0 if ranks else 0.0) if gold else None,
                       (1.0 / ranks[0] if ranks else 0.0) if gold else None,
                       sum(cited) / len(cited) if cited and gold else None,
                       (answer.status == "nothing_found") == bool(row.get("expect_nothing_found")),
                       ms))
    categories = {category: _score([s for s in scored if s[0] == category])
                  for category in dict.fromkeys(s[0] for s in scored)}
    return BenchmarkReport(categories, _score(scored))


def format_report(report: BenchmarkReport) -> str:
    def cell(value: float | None) -> str:
        return "-" if value is None else f"{value:.2f}"

    lines = [f"{'category':<17}{'questions':>10}{'recall@10':>11}{'MRR@10':>9}{'citations':>11}"
             f"{'nothing found':>15}{'median ms':>11}"]
    for name, score in [*report.categories.items(), ("overall", report.overall)]:
        lines.append(f"{name:<17}{score.questions:>10}{cell(score.recall_at_10):>11}{cell(score.mrr_at_10):>9}"
                     f"{cell(score.citation_precision):>11}{cell(score.nothing_found_correct):>15}"
                     f"{score.median_ms:>11.0f}")
    return "\n".join(lines)


def _score(rows: list[tuple]) -> CategoryScore:
    def mean(values: list[float | None]) -> float | None:
        kept = [v for v in values if v is not None]
        return sum(kept) / len(kept) if kept else None

    return CategoryScore(len(rows), mean([r[1] for r in rows]), mean([r[2] for r in rows]), mean([r[3] for r in rows]),
                         sum(1 for r in rows if r[4]) / len(rows) if rows else 0.0,
                         statistics.median([r[5] for r in rows]) if rows else 0.0)


def _gold_contents(catalogue: Catalogue, gold: list[str]) -> set[int]:
    contents: set[int] = set()
    names = {entry for entry in gold if not _SHA256.fullmatch(entry)}
    hashes = [entry for entry in gold if _SHA256.fullmatch(entry)]
    if hashes:
        contents |= {row[0] for row in catalogue.connection.execute(
            "SELECT id FROM contents WHERE sha256 = ANY(%s)", (hashes,))}
    if names:
        contents |= {content_id for content_id, path in catalogue.connection.execute(
            "SELECT content_id, path FROM files WHERE content_id IS NOT NULL") if Path(path).name in names}
    return contents
