"""Answers built only from the passages found, with a citation for each claim, or a plain "nothing found".

1. Search the question.
2. The decision model judges whether the passages hold what the question needs, and whether another search, for a
   code or a name they mention, would find what is missing. An extra search adds the best hit's codes and slide
   title to the question; the hits are merged and judged again.
3. Below the cut-off, or with no passages, the answer is "nothing found", and the writer is never asked (N3.3).
4. Otherwise the writer gets the passages as numbered sources, newest first, and must cite each claim. Citations to
   no source are removed; an answer left citing nothing is "nothing found".

In a conversation, a follow-up such as "and when does it move?" is first read in the light of the turns before it,
by the writer, as a question that stands on its own; that question is searched and answered, and the trace says how
it was read. Small talk ("hello", "thanks", "what can you do?") gets a friendly reply and searches nothing.

Every question is logged step by step (design/logging.md); a trace that showed or cited a piece the caller may not
open is never shown to them (logging rule 3).
"""
from __future__ import annotations

import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from ffdrive.core.catalogue import Catalogue
from ffdrive.engines.embeddings.interface import Embedder
from ffdrive.engines.answers.interface import AnswersUnavailable, DecisionModel, Writer
from ffdrive.engines.search_index.interface import SearchIndex
from ffdrive.search.pieces import codes_of
from ffdrive.search.search import SearchFilters, SearchHit, SearchResult, SearchUnavailable, search_pieces, where_of

SUPPORTS_CUTOFF = 0.65  # to tune (Stage 3); measured: clear cases score about 1.0, unrelated ones below 0.01
SKIP_EXTRA_ABOVE = 0.95  # clear single-hop support skips the second decision round-trip (N4.2)
MAX_EXTRA_SEARCHES = 2
TOP_FOR_DECISION = 10
EXTRA_SLOTS = 3  # places in the top ten kept for each extra search's new passages
PASSAGE_CHARS = 600  # of each passage shown to the models
EXTRA = {"none": 0, "one": 1, "two": 2}

# Each in a request of its own: asked together, the first score came out lower for a clearly supported question.
SUPPORTS = {"supports_answer": {"type": "noul", "instructions":
                                "Do these passages contain what is needed to answer the question?"}}
ANOTHER = {"needs_another_search": {
    "type": "choice",
    "instructions": "Would another search, for a code or a name these passages mention, find what is still missing "
                    "to answer the question?",
    "criteria": {"none": "no: the passages are enough, or another search would not help",
                 "one": "yes: one more search", "two": "yes: two more searches"}}}

WRITER_SYSTEM = (
    "You answer questions about an organisation's recordings and documents, using only the numbered sources given. "
    "Cite each claim with its source's number in square brackets, like [1]. Prefer the newest source. Where an older "
    "source says something different, say so and name both sources. When a source is marked 'dated by file time', "
    "say that its date comes from the file's time, not from inside it. If the sources do not answer the question, "
    "say only that they do not. Answer in a few sentences.")


MAX_TURNS = 3  # the turns before a follow-up that the writer reads it with
TURN_CHARS = 600  # of each earlier answer shown to the writer
QUESTION_CHARS = 400  # the longest question a follow-up is read as
FOLLOW_UP_SYSTEM = (
    "You rewrite a follow-up question from a conversation about an organisation's recordings and documents so that "
    "it stands on its own for a search. Use the earlier questions and answers only to fill in what the follow-up "
    "refers to, such as 'it', 'that slide' or 'the second one'. Keep codes, names and numbers exactly as written. If "
    "the follow-up already stands on its own, return it unchanged. Return only the question, on one line.")

# Small talk gets a friendly reply and searches nothing: only these whole messages, never a question that starts so.
_GREETINGS = {"hi", "hello", "hey", "hej", "hiya", "hi there", "hello there", "hey there", "good morning",
              "good afternoon", "good evening"}
_THANKS = {"thanks", "thank you", "thank you very much", "thanks a lot", "many thanks", "ok", "okay", "great",
           "cool", "nice", "perfect", "bye", "goodbye", "cheers"}
_ABOUT = {"who are you", "what are you", "what can you do", "what do you do", "how does this work", "help",
          "how do i use this", "what can i ask", "what can i ask you"}
GREETING_REPLY = ("Hello! Ask me anything about the recordings and documents you can open: what was said in a "
                  "meeting, what a slide shows, or what changed between two versions of a deck. I answer only from "
                  "your files, and every answer links to its sources.")
THANKS_REPLY = "You're welcome. Ask another question whenever you like."
ABOUT_REPLY = ("I answer questions from your organisation's recordings and documents: what was said, what the "
               "slides show, and which version says what. Each answer cites its sources, so you can open the exact "
               "moment of a recording or page of a document. If your files don't hold the answer, I say so instead "
               "of guessing.")


@dataclass(frozen=True)
class Turn:
    """An earlier question in a conversation, and the answer it got."""
    question: str
    answer: str


@dataclass(frozen=True)
class Citation:
    n: int
    piece_id: int
    name: str
    link: str
    where: str
    date_label: str


@dataclass
class Answer:
    status: str  # answered, nothing_found, passages (the models are not available)
    text: str | None
    citations: list[Citation]
    hits: list[SearchHit]
    trace_id: str
    message: str | None = None
    steps: list[dict] = field(default_factory=list)


def answer_question(catalogue: Catalogue, index: SearchIndex, embedder: Embedder | None, question: str, *,
                    principals: frozenset[str], decision: DecisionModel, writer: Writer, actor: str = "user",
                    filters: SearchFilters | None = None, history: Sequence[Turn] = ()) -> Answer:
    """The answer to `question`. With `history`, the turns of the conversation before it, a follow-up is first read
    as a question that stands on its own; the log keeps the question as asked."""
    started, trace_id, steps = time.monotonic(), uuid.uuid4().hex, []
    friendly = small_talk(question)
    if friendly is not None:
        return Answer("chat", friendly, [], [], trace_id)
    asked = question
    read_as: list[dict] = []
    if history:
        question = standalone_question(writer, question, history)
        read_as.append({"step": "follow-up", "question": question})
    try:
        result = search_pieces(catalogue, index, embedder, question, principals=principals, filters=filters)
    except SearchUnavailable:
        _log(catalogue, trace_id, actor, principals, asked, "ask", read_as, "failed", None, [], [], started)
        raise
    hits, steps = result.hits, read_as + list(result.steps)
    answer = Answer("nothing_found", None, [], hits, trace_id, steps=steps)
    try:
        supports = _supports(decision, question, hits, steps) if hits else 0.0
        if hits and supports >= SKIP_EXTRA_ABOVE:
            steps.append({"step": "decide", "question": "needs_another_search", "choice": "none",
                          "skipped": "high support"})
            planned = 0
        else:
            planned = min(EXTRA.get(_another(decision, question, hits, steps), 0), MAX_EXTRA_SEARCHES) if hits else 0
        lists = [hits]
        for n in range(planned):
            if n >= len(hits):  # no passage left to take codes and a title from
                break
            query = _extra_query(question, hits[n:])
            more = search_pieces(catalogue, index, embedder, query, principals=principals, filters=filters)
            steps.append({"step": "extra search", "query": query, "found": len(more.hits)})
            lists.append(more.hits)
            hits = _composed(lists)
        if planned:
            supports = _supports(decision, question, hits, steps)
        answer.hits = hits
        if hits and supports >= SUPPORTS_CUTOFF:
            sources = _newest_first(hits)
            begun = time.monotonic()
            reply = writer.write(WRITER_SYSTEM, _sources_message(question, sources))
            steps.append({"step": "write", "model": getattr(writer, "model", type(writer).__name__),
                          "ms": round((time.monotonic() - begun) * 1000)})
            text, citations = _cited(reply, sources)
            if citations:
                answer.status, answer.text, answer.citations = "answered", text, citations
            else:
                steps.append({"step": "check", "detail": "the answer cited no source: nothing found"})
    except AnswersUnavailable as e:
        answer.status, answer.message = "passages", str(e)
        steps.append({"step": "answers", "detail": str(e)})
    _log(catalogue, trace_id, actor, principals, asked, "ask", steps, answer.status, answer.text,
         [hit.piece_id for hit in answer.hits], [c.piece_id for c in answer.citations], started)
    return answer


def small_talk(message: str) -> str | None:
    """A friendly reply to a greeting, a thanks or a question about what this assistant does; None for anything else,
    which is searched. Only the whole message counts, so "hi, when does the launch move?" is a question."""
    said = " ".join(re.findall(r"[a-z']+", message.lower()))
    if said in _GREETINGS:
        return GREETING_REPLY
    if said in _THANKS:
        return THANKS_REPLY
    if said in _ABOUT:
        return ABOUT_REPLY
    return None


def standalone_question(writer: Writer, question: str, history: Sequence[Turn]) -> str:
    """The follow-up `question` read as a question that stands on its own, by the writer, in the light of the last
    MAX_TURNS turns. Without the writer, or when it gives nothing usable, the question before it and this one
    together, so the search still has what the follow-up refers to."""
    recent = list(history)[-MAX_TURNS:]
    if not recent:
        return question
    conversation = "\n\n".join(f"Question: {turn.question.strip()}\nAnswer: {turn.answer.strip()[:TURN_CHARS]}"
                                for turn in recent)
    try:
        reply = writer.write(FOLLOW_UP_SYSTEM, f"Conversation so far:\n{conversation}\n\nFollow-up: {question.strip()}")
    except AnswersUnavailable:
        reply = ""
    read_as = next((line.strip().strip('"“”').removeprefix("Question:").strip()
                    for line in reply.splitlines() if line.strip()), "")
    return read_as[:QUESTION_CHARS] if read_as else f"{recent[-1].question.strip()} {question.strip()}"


def log_search(catalogue: Catalogue, query: str, principals: frozenset[str], result: SearchResult, started: float,
               actor: str = "user") -> str:
    """Log a search that showed passages only; returns its trace id."""
    trace_id = uuid.uuid4().hex
    _log(catalogue, trace_id, actor, principals, query, "search", result.steps, "passages", None,
         [hit.piece_id for hit in result.hits], [], started)
    return trace_id


def question_trace(catalogue: Catalogue, trace_id: str, *, principals: frozenset[str]) -> dict | None:
    """How a question was answered, step by step; None when there is no such trace, or when it showed or cited a
    piece the caller may not open (logging rule 3)."""
    row = catalogue.connection.execute(
        "SELECT trace_id, asked_at, actor, query, mode, steps, status, answer, shown_piece_ids, cited_piece_ids, "
        "duration_ms FROM question_log WHERE trace_id = %s", (trace_id,)).fetchone()
    if row is None:
        return None
    pieces = set(row[8]) | set(row[9])
    if pieces:
        allowed = sorted(set(principals) | {"*"})
        visible = {r[0] for r in catalogue.connection.execute(
            "SELECT piece_id FROM piece_access WHERE piece_id = ANY(%s) AND allowed_principals && %s::text[]",
            (sorted(pieces), allowed))}
        if visible != pieces:
            return None
    keys = ("trace_id", "asked_at", "actor", "query", "mode", "steps", "status", "answer", "shown_piece_ids",
            "cited_piece_ids", "duration_ms")
    trace = dict(zip(keys, row))
    # how many passages the final check withheld stays in the log: shown, it would tell of files the caller may not open
    trace["steps"] = [{k: v for k, v in step.items() if k != "dropped"} for step in trace["steps"]]
    return trace


def date_label(hit: SearchHit) -> str:
    if hit.source_date is None:
        return "date unknown"
    label = f"{hit.source_date.day} {hit.source_date:%b %Y}"
    return f"{label}, dated by file time" if hit.date_source == "file_mtime" else label


# --- the steps --------------------------------------------------------------------------------------------------------

def _state(question: str, hits: list[SearchHit]) -> str:
    lines = [f"Question: {question}", "Passages:"]
    for n, hit in enumerate(hits[:TOP_FOR_DECISION], start=1):
        lines.append(f"[{n}] {_heading(hit)}: {_passage(hit)}")
    return "\n".join(lines)


def _supports(decision: DecisionModel, question: str, hits: list[SearchHit], steps: list[dict]) -> float:
    begun = time.monotonic()
    score = float(decision.decide(_state(question, hits), SUPPORTS)["supports_answer"]["noul"])
    steps.append({"step": "decide", "question": "supports_answer", "score": round(score, 3),
                  "cutoff": SUPPORTS_CUTOFF, "ms": round((time.monotonic() - begun) * 1000)})
    return score


def _another(decision: DecisionModel, question: str, hits: list[SearchHit], steps: list[dict]) -> str:
    begun = time.monotonic()
    reply = decision.decide(_state(question, hits), ANOTHER)["needs_another_search"]
    steps.append({"step": "decide", "question": "needs_another_search", "choice": reply["choice"],
                  "confidence": round(float(reply.get("confidence", 0.0)), 3),
                  "ms": round((time.monotonic() - begun) * 1000)})
    return reply["choice"]


def _extra_query(question: str, hits: list[SearchHit]) -> str:
    """The question with the exact codes and slide title of the best hit that has codes, else of the best hit."""
    best = next((hit for hit in hits[:3] if codes_of(f"{hit.slide_text}\n{hit.spoken_text}")), hits[0])
    codes = codes_of(f"{best.slide_text}\n{best.spoken_text}")
    title = next((line.strip() for line in best.slide_text.splitlines() if line.strip()), "")
    return " ".join(part for part in (question, " ".join(codes), title) if part)


def _composed(lists: list[list[SearchHit]]) -> list[SearchHit]:
    """The first search's passages with places kept in the top ten for each extra search's new ones (spec §5 Step 4:
    7 + 3), so what an extra search finds reaches the decision and the writer; the rest follow, each passage once."""
    first, extras = lists[0], lists[1:]
    keep = max(TOP_FOR_DECISION - EXTRA_SLOTS * len(extras), 0)
    seen: set[int] = set()
    top: list[SearchHit] = []
    rest: list[SearchHit] = []

    def take(hit: SearchHit, into: list[SearchHit]) -> None:
        if hit.piece_id not in seen:
            seen.add(hit.piece_id)
            into.append(hit)

    for hit in first[:keep]:
        take(hit, top)
    for extra in extras:
        for hit in [h for h in extra if h.piece_id not in seen][:EXTRA_SLOTS]:
            take(hit, top)
    for hit in [*first[keep:], *(h for extra in extras for h in extra)]:
        take(hit, rest)
    return top + rest


def _newest_first(hits: list[SearchHit]) -> list[SearchHit]:
    from ffdrive.processing.versions import revision_sort_key

    def key(hit: SearchHit):
        revision = revision_sort_key(hit.revision) if hit.revision else None
        return (hit.source_date is None, -(hit.source_date.timestamp() if hit.source_date else 0.0),
                revision is None, tuple(-x if isinstance(x, int) else 0 for x in (revision or ())[1:]))

    return sorted(hits[:TOP_FOR_DECISION], key=key)


def _heading(hit: SearchHit) -> str:
    parts = [hit.name, where_of(hit)]
    if hit.revision:
        parts.append(f"Rev {hit.revision}")
    parts.append(date_label(hit))
    if hit.older_version:
        parts.append(hit.older_version)
    return ", ".join(parts)


def _passage(hit: SearchHit) -> str:
    text = " ".join(part for part in (hit.slide_text, hit.spoken_text) if part)
    return " ".join(text.split())[:PASSAGE_CHARS]


def _sources_message(question: str, sources: list[SearchHit]) -> str:
    lines = [f"Question: {question}", "", "Sources:"]
    for n, hit in enumerate(sources, start=1):
        lines += [f"[{n}] {_heading(hit)}", _passage(hit), ""]
    return "\n".join(lines).rstrip()


_GROUP = re.compile(r"\[(\d+(?:\s*(?:[-–,;]|and)\s*\d+)+)\]")


def _cited(reply: str, sources: list[SearchHit]) -> tuple[str, list[Citation]]:
    """The answer with its citations checked: groups such as [1, 2] or [1-3] become one per source, and citations
    to no source are removed. Returns the text and the citations, in the order of the sources."""
    def one_each(match: re.Match) -> str:
        numbers: list[int] = []
        for part in re.split(r"\s*(?:,|;|and)\s*", match.group(1)):
            ends = [int(x) for x in re.split(r"\s*[-–]\s*", part)]
            numbers += range(ends[0], ends[-1] + 1) if len(ends) == 2 and 0 <= ends[1] - ends[0] <= 20 else ends[:1]
        return "".join(f"[{n}]" for n in numbers)

    used: set[int] = set()

    def checked(match: re.Match) -> str:
        n = int(match.group(1))
        if 1 <= n <= len(sources):
            used.add(n)
            return match.group(0)
        return ""

    text = re.sub(r"\[(\d+)\]", checked, _GROUP.sub(one_each, reply))
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text).strip()
    citations = [Citation(n, sources[n - 1].piece_id, sources[n - 1].name, sources[n - 1].link,
                          where_of(sources[n - 1]), date_label(sources[n - 1])) for n in sorted(used)]
    return text, citations


def _log(catalogue: Catalogue, trace_id: str, actor: str, principals: frozenset[str], query: str, mode: str,
         steps: list[dict], status: str, answer: str | None, shown: list[int], cited: list[int],
         started: float) -> None:
    catalogue.connection.execute(
        "INSERT INTO question_log (trace_id, actor, principals, query, mode, steps, status, answer, shown_piece_ids, "
        "cited_piece_ids, duration_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (trace_id, actor, sorted(set(principals) | {"*"}), query, mode, Jsonb(steps), status, answer, shown, cited,
         round((time.monotonic() - started) * 1000)))
