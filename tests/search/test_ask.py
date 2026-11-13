"""Answers built only from the passages found, with citations; the question log; and the benchmark."""
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import NOWHERE, place_with
from decks import REV_B, REV_C, make_deck
from fakes import speaking
from signing_in import signed_in
from ffdrive.engines.answers.interface import AnswersUnavailable
from ffdrive.search.ask import FOLLOW_UP_SYSTEM, Turn, answer_question, question_trace
from ffdrive.search.benchmark import run_benchmark
from ffdrive.engines.embeddings.hashing import HashEmbedder
from ffdrive.search.vectors import embed_pending
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.engines.answers.ollama import OllamaModels
from ffdrive.search.outbox import drain_outbox
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.pieces import rebuild_pieces
from ffdrive.storage.scan import scan_place
from ffdrive.web.app import create_app

GUEST, HR = frozenset({"guest"}), frozenset({"hr"})
FIXTURES = Path(__file__).parents[1] / "fixtures"
PLAN = ["Plan overview", "Budget for quarter one is 120 thousand", "Budget for quarter two is 150 thousand"]


def doc(cat, path):
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def ready(cat, target, tmp_path):
    embed_pending(cat, HashEmbedder(), tmp_path / "data")
    drain_outbox(cat, target)


def dated(cat, content_id, day, source):
    cat.connection.execute("UPDATE files SET doc_date = %s, date_source = %s WHERE content_id = %s",
                           (day, source, content_id))
    rebuild_pieces(cat, content_id)


def talk(cat, tmp_path, slide_id, said, start=14.0, end=24.0):
    """A recording showing one slide from `start` to `end` while `said` is said, written straight into the catalogue."""
    path = tmp_path / "Talk.mp4"
    path.write_bytes(b"not really a video")
    rec = cat.add_source("recording", path, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    cat.add_span(rec, SlideSpan(slide_id, ScreenKind.SLIDE, start, end))
    cat.save_sentences(rec, [LinkedSentence(Sentence(start + 1, start + 4, said), slide_id)])
    rebuild_pieces(cat, rec)
    return rec


def ask(cat, target, question, decision, writer, principals=GUEST):
    return answer_question(cat, target, HashEmbedder(), question, principals=principals, decision=decision,
                           writer=writer)


def test_below_the_cutoff_says_nothing_found_without_writing(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    writer = fake_writer("The budget is 120 thousand [1].")
    answer = ask(cat, os_target, "What is the budget for quarter one?", fake_decision(supports=0.2), writer)
    assert answer.status == "nothing_found" and answer.text is None and writer.calls == []
    assert answer.hits  # the closest passages still come


def test_an_answer_cites_its_sources_and_links_the_moment(cat, tmp_path, os_target, fake_decision, fake_writer):
    roadmap = make_deck(tmp_path / "Roadmap.pdf", ["Kickoff", "Launch plan"])
    scan_place(cat, place_with(tmp_path / "hr", roadmap), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])  # the guest finds the recording that shows it, not the PDF
    launch_slide = add_pdf(cat, roadmap)[1]
    rec = talk(cat, tmp_path, launch_slide, "The launch moves to the second quarter.")
    ready(cat, os_target, tmp_path)
    answer = ask(cat, os_target, "When does the launch move?", fake_decision(),
                 fake_writer("The launch moves to the second quarter [1]."))
    assert answer.status == "answered"
    [citation] = answer.citations
    assert (citation.n, citation.name, citation.link, citation.where) == (1, "Talk.mp4", f"#/library/{rec}?t=14",
                                                                        "00:00:14, slide 2")


def test_grouped_citations_count_as_each_source(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    for reply in ("Quarter one is 120 thousand and quarter two 150 thousand [1, 2].",
                  "Quarter one is 120 thousand and quarter two 150 thousand [1-2]."):
        answer = ask(cat, os_target, "What are the budgets for quarter one and two?", fake_decision(),
                     fake_writer(reply))
        assert [c.n for c in answer.citations] == [1, 2]


def test_citations_outside_the_sources_are_dropped_and_an_uncited_answer_is_nothing_found(
        cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    kept = ask(cat, os_target, "What is the budget for quarter one?", fake_decision(),
               fake_writer("It is 120 thousand [1][9]."))
    assert [c.n for c in kept.citations] == [1] and "[9]" not in kept.text
    uncited = ask(cat, os_target, "What is the budget for quarter one?", fake_decision(),
                  fake_writer("It is 120 thousand [9]."))
    assert uncited.status == "nothing_found" and uncited.citations == []


def test_sources_go_newest_first_and_file_time_dates_say_so(cat, tmp_path, os_target, fake_decision, fake_writer):
    deck = doc(cat, make_deck(tmp_path / "Radio deck.pdf", ["Radio 4490 overview", "Radio 4490 uses chip X10"]))
    dated(cat, deck, "2026-03-10", "file_mtime")
    rec = talk(cat, tmp_path, cat.slides_of_source(deck)[0], "Radio 4490 uses chip X9.", start=0.0, end=10.0)
    dated(cat, rec, "2026-01-15", "metadata")
    ready(cat, os_target, tmp_path)
    writer = fake_writer("Radio 4490 uses chip X10 [1]; the January talk said X9 [2].")
    ask(cat, os_target, "Which chip does Radio 4490 use?", fake_decision(), writer)
    sources = writer.calls[0][1]
    assert sources.index("Radio deck.pdf") < sources.index("Talk.mp4")
    assert "10 Mar 2026, dated by file time" in sources and "15 Jan 2026" in sources
    assert "15 Jan 2026, dated by file time" not in sources


def test_an_extra_search_runs_when_the_decision_asks_for_one(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Radio.pdf", ["Radio overview", "Radio 4490 power budget", "Cooling plan"]))
    ready(cat, os_target, tmp_path)
    answer = ask(cat, os_target, "How much power does the radio draw?", fake_decision(extra="one"),
                 fake_writer("It draws a lot [1]."))
    extra = [step for step in answer.steps if step["step"] == "extra search"]
    assert len(extra) == 1 and "4490" in extra[0]["query"]


def test_a_trace_showing_a_file_the_caller_cannot_open_is_hidden(cat, tmp_path, os_target, fake_decision, fake_writer):
    pay = make_deck(tmp_path / "Pay scales.pdf", ["Pay scales overview", "Pay scale for engineers is 7"])
    scan_place(cat, place_with(tmp_path / "hr", pay), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])
    doc(cat, pay)
    ready(cat, os_target, tmp_path)
    answer = ask(cat, os_target, "What is the pay scale for engineers?", fake_decision(),
                 fake_writer("Scale 7 [1]."), principals=HR)
    assert question_trace(cat, answer.trace_id, principals=GUEST) is None
    trace = question_trace(cat, answer.trace_id, principals=HR)
    assert trace["status"] == "answered" and trace["query"] == "What is the pay scale for engineers?"


def test_when_ollama_is_down_passages_still_come_with_how_to_start_it(db, cat, tmp_path, os_target):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                     engines=speaking(embeddings=HashEmbedder(), answers=OllamaModels(url=NOWHERE),
                                      search_index=os_target))
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        reply = client.post("/api/ask", json={"question": "What is the budget for quarter one?"})
    assert reply.status_code == 200
    body = reply.json()
    assert body["status"] == "passages" and body["hits"] and "ollama serve" in body["message"]


def test_the_benchmark_scores_the_smoke_questions(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Roadmap.pdf", ["Kickoff", "Launch plan: the launch moves to the second quarter",
                                                  "Quarter 1 budget is 120 thousand euro",
                                                  "Quarter 2 budget is 150 thousand euro"]))
    doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    ready(cat, os_target, tmp_path)
    report = run_benchmark(cat, os_target, HashEmbedder(), FIXTURES / "benchmark_smoke.jsonl",
                           decision=fake_decision(), writer=fake_writer("See [1]."))
    assert set(report.categories) == {"single_file", "number_trap", "superseded_trap", "unanswerable"}
    assert report.categories["single_file"].recall_at_10 == 1.0
    assert report.categories["unanswerable"].recall_at_10 is None  # nothing to find
    assert all(c.recall_at_10 is None or 0 <= c.recall_at_10 <= 1 for c in report.categories.values())
    assert cat.connection.execute("SELECT count(*) FROM question_log WHERE actor = 'benchmark'").fetchone()[0] == 8


def a_hit(piece_id, text):
    """A search hit made by hand, for tests that control what search returns."""
    from ffdrive.search.search import SearchHit
    return SearchHit(piece_id=piece_id, content_id=piece_id, content_kind="pdf", name=f"File {piece_id}.pdf", places=[],
                     page_number=1, start_s=None, end_s=None, slide_id=None, slide_text=text, spoken_text="",
                     revision=None, source_date=None, date_source="unknown", older_version=None, score=1.0,
                     link=f"#/library/{piece_id}?page=1")


def test_an_extra_search_with_a_single_hit_does_not_fail(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Note.pdf", ["Radio 4490 thermal limit is 85 degrees"]))
    ready(cat, os_target, tmp_path)
    answer = ask(cat, os_target, "How hot may the radio run?", fake_decision(extra="two"), fake_writer("85 degrees [1]."))
    assert answer.status == "answered"
    assert cat.connection.execute("SELECT count(*) FROM question_log").fetchone()[0] == 1


def test_an_extra_searchs_new_passage_reaches_the_writer(cat, monkeypatch, fake_decision, fake_writer):
    import ffdrive.search.ask as ask_module
    from ffdrive.search.search import SearchResult
    first = [a_hit(n, f"Radio 4490 overview part {n}") for n in range(1, 13)]  # 12 hits: the top 10 are full
    replies = iter([SearchResult(first, []), SearchResult([a_hit(99, "Radio 4490 thermal limit is 85 degrees")], [])])
    monkeypatch.setattr(ask_module, "search_pieces", lambda *args, **kwargs: next(replies))
    writer = fake_writer("It may reach 85 degrees [1].")
    answer_question(cat, None, None, "How hot may the radio run?", principals=GUEST, decision=fake_decision(extra="one"),
                    writer=writer)
    assert "85 degrees" in writer.calls[0][1]


def test_a_trace_never_shows_how_many_passages_were_withheld(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    answer = ask(cat, os_target, "What is the budget for quarter one?", fake_decision(), fake_writer("120 thousand [1]."))
    trace = question_trace(cat, answer.trace_id, principals=GUEST)
    assert all("dropped" not in step for step in trace["steps"])


def test_the_benchmark_stops_when_the_answer_models_are_missing(cat, tmp_path, os_target, fake_writer):
    from ffdrive.engines.answers.interface import AnswersUnavailable

    class Down:
        def decide(self, state, questions):
            raise AnswersUnavailable("Answers are not available: start Ollama (ollama serve).")

    doc(cat, make_deck(tmp_path / "Roadmap.pdf", ["Kickoff", "Launch plan: the launch moves to the second quarter"]))
    ready(cat, os_target, tmp_path)
    with pytest.raises(AnswersUnavailable, match="ollama serve"):
        run_benchmark(cat, os_target, HashEmbedder(), FIXTURES / "benchmark_smoke.jsonl", decision=Down(),
                      writer=fake_writer("unused"))


def test_high_support_question_skips_extra_search_call_and_logs_why(cat, tmp_path, os_target, fake_decision, fake_writer):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    decision = fake_decision(supports=0.98, extra="two")
    answer = ask(cat, os_target, "What is the budget for quarter one?", decision,
                 fake_writer("The budget is 120 thousand [1]."))
    assert answer.status == "answered"
    # Only 1 decision call (supports_answer); needs_another_search was skipped!
    assert len(decision.states) == 1
    skipped = [s for s in answer.steps if s.get("question") == "needs_another_search"]
    assert skipped == [{"step": "decide", "question": "needs_another_search", "choice": "none", "skipped": "high support"}]


def test_demo_persona_switching_is_off_by_default_and_filters_live_when_enabled(db, cat, tmp_path, os_target):
    open_pdf = make_deck(tmp_path / "Open Roadmap.pdf", ["Public overview", "Open milestone in Q2"])
    hr_pdf = make_deck(tmp_path / "HR Compensation.pdf", ["HR overview", "Restricted bonus band 9"])
    open_site = place_with(tmp_path / "open", open_pdf)
    hr_site = place_with(tmp_path / "hr", hr_pdf)
    scan_place(cat, open_site, name="Open site", kind="shared_site")
    scan_place(cat, hr_site, name="HR site", kind="shared_site")
    Inventory(cat).set_place_access("HR site", ["hr-only"])
    doc(cat, open_site / open_pdf.name)
    doc(cat, hr_site / hr_pdf.name)
    ready(cat, os_target, tmp_path)

    # 1. Default app: switching personas is disabled (404).
    default_app = create_app(
        data_dir=tmp_path / "data",
        out_dir=tmp_path / "out",
        engines=speaking(embeddings=HashEmbedder(), search_index=os_target),
    )
    with signed_in(TestClient(default_app, base_url="http://127.0.0.1")) as client:
        assert client.get("/api/health").json()["demo_personas"] is None
        assert client.post("/api/demo-persona", json={"name": "HR"}).status_code == 404

    # 2. Opt-in demo_personas + enforce_library_access: live switching filters Library, Search, and Export!
    demo_app = create_app(
        data_dir=tmp_path / "data",
        out_dir=tmp_path / "out",
        engines=speaking(embeddings=HashEmbedder(), search_index=os_target),
        demo_personas={"Everyone": frozenset({"*"}), "HR Lead": frozenset({"hr-only"})},
        enforce_library_access=True,
    )
    with signed_in(TestClient(demo_app, base_url="http://127.0.0.1")) as client:
        health = client.get("/api/health").json()
        assert health["viewing_as"] == "Everyone"
        assert [p["name"] for p in health["demo_personas"]] == ["Everyone", "HR Lead"]
        assert [i["name"] for i in client.get("/api/items").json()] == ["Open Roadmap.pdf"]
        guest_hits = client.post("/api/search", json={"query": "bonus band 9"}).json()["hits"]
        assert all(h["name"] != "HR Compensation.pdf" for h in guest_hits)
        assert client.get("/api/export/summary").json()["items"] == 1

        # Reject unlisted persona names so callers can never inject arbitrary principals.
        assert client.post("/api/demo-persona", json={"name": "admin"}).status_code == 400

        # Switch to HR Lead and verify Library, Search, and Export immediately reflect HR access.
        switched = client.post("/api/demo-persona", json={"name": "HR Lead"})
        assert switched.status_code == 200 and switched.json()["viewing_as"] == "HR Lead"
        assert {i["name"] for i in client.get("/api/items").json()} == {"Open Roadmap.pdf", "HR Compensation.pdf"}
        hits = client.post("/api/search", json={"query": "bonus band 9"}).json()["hits"]
        assert hits and hits[0]["name"] == "HR Compensation.pdf"
        assert client.get("/api/export/summary").json()["items"] == 2


def test_mvp_benchmark_covers_all_six_categories_and_scores_cleanly(cat, tmp_path, os_target, fake_writer):
    from decks import REV_A

    roadmap_slides = add_pdf(cat, make_deck(tmp_path / "Roadmap.pdf", [
        "Kickoff",
        "Launch plan: the launch moves to the second quarter",
        "Quarter 1 budget is 120 thousand euro",
        "Quarter 2 budget is 150 thousand euro",
    ]))
    doc(cat, make_deck(tmp_path / "Architecture Rev A.pdf", REV_A))
    doc(cat, make_deck(tmp_path / "Architecture Rev B.pdf", REV_B))
    doc(cat, make_deck(tmp_path / "Architecture Rev C.pdf", REV_C))
    doc(cat, make_deck(tmp_path / "Thermal Spec.pdf", [
        "Chip X10 thermal envelope: maximum junction temperature is 105 degrees",
        "Chip X10 cooling curve: at 45 degrees ambient, fan duty must reach 80 percent",
    ]))
    doc(cat, make_deck(tmp_path / "Deployment Guide.pdf", [
        "Pilot deployment in Göteborg runs at Lindholmen tower with 3 active carrier sectors",
        "Radio 4490 fronthaul requires 25G fibre links; maintenance window is 02:00 to 04:00 CET",
    ]))
    townhall_path = tmp_path / "Townhall.mp4"
    townhall_path.write_bytes(b"townhall-recording-bytes")
    rec_id = cat.add_source(
        "recording", townhall_path, townhall_path.stat().st_size,
        hashlib.sha256(townhall_path.read_bytes()).hexdigest(),
    )
    cat.add_span(rec_id, SlideSpan(roadmap_slides[1], ScreenKind.SLIDE, 10.0, 35.0))
    cat.save_sentences(rec_id, [
        LinkedSentence(
            Sentence(12.0, 20.0, "The field trial freeze date is 18 March before the Q2 launch."),
            roadmap_slides[1],
        ),
        LinkedSentence(
            Sentence(21.0, 30.0, "We delayed antenna calibration on the Göteborg pilot due to icing winds."),
            roadmap_slides[1],
        ),
    ])
    rebuild_pieces(cat, rec_id)
    ready(cat, os_target, tmp_path)

    unanswerable_terms = ("Tokyo", "football", "canteen", "Madrid", "Kiruna")

    class DomainDecision:
        def decide(self, state: str, questions: dict) -> dict:
            is_unanswerable = any(term in state for term in unanswerable_terms)
            score = 0.08 if is_unanswerable else 0.99
            out = {}
            if "supports_answer" in questions:
                out["supports_answer"] = {"type": "noul", "noul": score}
            if "needs_another_search" in questions:
                out["needs_another_search"] = {
                    "type": "choice",
                    "choice": "none",
                    "confidence": 1.0,
                    "probabilities": {"none": 1.0, "one": 0.0, "two": 0.0},
                }
            return out

    class DomainWriter:
        def write(self, system: str, user: str) -> str:
            for line in user.splitlines():
                if line.startswith("[") and "Architecture Rev C.pdf" in line:
                    tag = line.split("]", 1)[0] + "]"
                    return f"Supported by {tag}."
            return "Supported by [1]."

    report = run_benchmark(
        cat, os_target, HashEmbedder(), FIXTURES / "benchmark_mvp.jsonl",
        decision=DomainDecision(), writer=DomainWriter(),
    )
    assert set(report.categories) == {
        "single_file", "number_trap", "superseded_trap", "forward_chain", "backward_chain", "unanswerable",
    }
    assert report.overall.questions == 28
    assert report.overall.nothing_found_correct == 1.0
    assert report.overall.recall_at_10 == 1.0
    assert report.categories["superseded_trap"].citation_precision == 1.0


# --- a conversation: follow-up questions, and small talk ---------------------------------------------------------------

class ConversationWriter:
    """Reads a follow-up as told, and answers as told; every call remembered."""

    def __init__(self, read_as: str, reply: str):
        self.read_as, self.reply, self.calls = read_as, reply, []

    def write(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.read_as if system == FOLLOW_UP_SYSTEM else self.reply


class DownWriter:
    def write(self, system: str, user: str) -> str:
        raise AnswersUnavailable("start it with: ollama serve")


def launch_talk(cat, tmp_path, os_target):
    roadmap = make_deck(tmp_path / "Roadmap.pdf", ["Kickoff", "Launch plan"])
    scan_place(cat, place_with(tmp_path / "team", roadmap), name="team")
    talk(cat, tmp_path, add_pdf(cat, roadmap)[1], "The launch moves to the second quarter.")
    ready(cat, os_target, tmp_path)


def test_a_follow_up_is_searched_and_answered_as_a_question_that_stands_on_its_own(cat, tmp_path, os_target,
                                                                                  fake_decision):
    launch_talk(cat, tmp_path, os_target)
    writer = ConversationWriter("When does the launch move?", "It moves to the second quarter [1].")
    history = [Turn("What is on the launch plan slide?", "The launch plan for the product [1].")]
    answer = answer_question(cat, os_target, HashEmbedder(), "and when does it move?", principals=GUEST,
                             decision=fake_decision(), writer=writer, history=history)
    assert answer.status == "answered"
    system, user = writer.calls[0]
    assert system == FOLLOW_UP_SYSTEM
    assert "What is on the launch plan slide?" in user and "and when does it move?" in user
    assert {"step": "follow-up", "question": "When does the launch move?"} in answer.steps
    assert "When does the launch move?" in writer.calls[-1][1]  # the answer is written for the full question
    assert question_trace(cat, answer.trace_id, principals=GUEST)["query"] == "and when does it move?"  # as asked


def test_without_the_writer_a_follow_up_is_searched_with_the_question_before_it(cat, tmp_path, os_target,
                                                                               fake_decision):
    launch_talk(cat, tmp_path, os_target)
    answer = answer_question(cat, os_target, HashEmbedder(), "and when does it move?", principals=GUEST,
                             decision=fake_decision(), writer=DownWriter(),
                             history=[Turn("What does the launch plan say?", "Nothing in the files answers this.")])
    assert {"step": "follow-up", "question": "What does the launch plan say? and when does it move?"} in answer.steps
    assert answer.status == "passages" and answer.hits


def test_a_question_without_a_conversation_is_searched_as_it_is(cat, tmp_path, os_target, fake_decision):
    launch_talk(cat, tmp_path, os_target)
    writer = ConversationWriter("never used", "It moves to the second quarter [1].")
    answer = answer_question(cat, os_target, HashEmbedder(), "When does the launch move?", principals=GUEST,
                             decision=fake_decision(), writer=writer)
    assert [system for system, _ in writer.calls] != [] and FOLLOW_UP_SYSTEM not in [s for s, _ in writer.calls]
    assert not [step for step in answer.steps if step.get("step") == "follow-up"]


@pytest.mark.parametrize("said", ["Hello!", "hi there", "Thanks", "what can you do?"])
def test_small_talk_gets_a_friendly_reply_without_searching(cat, fake_decision, fake_writer, said):
    writer = fake_writer("never used")
    answer = answer_question(cat, None, None, said, principals=GUEST, decision=fake_decision(), writer=writer)
    assert (answer.status, answer.citations, answer.hits) == ("chat", [], [])
    assert answer.text and writer.calls == []


def test_a_real_question_that_starts_like_small_talk_is_still_searched(cat, tmp_path, os_target, fake_decision,
                                                                      fake_writer):
    launch_talk(cat, tmp_path, os_target)
    answer = answer_question(cat, os_target, HashEmbedder(), "Hi, when does the launch move?", principals=GUEST,
                             decision=fake_decision(), writer=fake_writer("It moves to the second quarter [1]."))
    assert answer.status == "answered"


def test_the_ask_api_greets_and_takes_the_conversation_so_far(db, cat, tmp_path, os_target):
    doc(cat, make_deck(tmp_path / "Plan.pdf", PLAN))
    ready(cat, os_target, tmp_path)
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "out",
                     engines=speaking(embeddings=HashEmbedder(), answers=OllamaModels(url=NOWHERE),
                                      search_index=os_target))
    with signed_in(TestClient(app, base_url="http://127.0.0.1")) as client:
        hello = client.post("/api/ask", json={"question": "Hello"})
        follow = client.post("/api/ask", json={"question": "and for quarter two?", "history": [
            {"question": "What is the budget for quarter one?", "answer": "120 thousand [1]."}]})
        too_long = client.post("/api/ask", json={"question": "and?", "history": [{"question": "q", "answer": "a"}] * 21})
    assert hello.status_code == 200 and hello.json()["status"] == "chat" and hello.json()["text"]
    assert follow.status_code == 200 and follow.json()["status"] == "passages" and follow.json()["hits"]
    assert too_long.status_code == 422
