from __future__ import annotations

from psycopg.types.json import Jsonb

from ffdrive.db.catalogue import Catalogue

# The fields of a logged question, in the order logged_question gives them.
QUESTION_FIELDS = ("trace_id", "asked_at", "actor", "query", "mode", "steps", "status", "answer", "shown_piece_ids",
                   "cited_piece_ids", "duration_ms")


def log_question(catalogue: Catalogue, trace_id: str, actor: str, principals: list[str], query: str, mode: str,
                 steps: list[dict], status: str, answer: str | None, shown: list[int], cited: list[int],
                 duration_ms: int) -> None:
    """Write down one search or answer: who asked what, as whom, each step taken, and the pieces shown and cited."""
    catalogue.connection.execute(
        "INSERT INTO question_log (trace_id, actor, principals, query, mode, steps, status, answer, shown_piece_ids, "
        "cited_piece_ids, duration_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (trace_id, actor, principals, query, mode, Jsonb(steps), status, answer, shown, cited, duration_ms))


def logged_question(catalogue: Catalogue, trace_id: str) -> tuple | None:
    """A logged question's QUESTION_FIELDS; None when there is no such trace."""
    return catalogue.connection.execute(
        "SELECT trace_id, asked_at, actor, query, mode, steps, status, answer, shown_piece_ids, cited_piece_ids, "
        "duration_ms FROM question_log WHERE trace_id = %s", (trace_id,)).fetchone()
