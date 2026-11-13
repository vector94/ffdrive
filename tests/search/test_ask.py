"""Answers built only from the passages found, with citations; the question log; and the benchmark."""
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import NOWHERE, place_with
from decks import REV_B, REV_C, make_deck
from fakes import speaking
from ffdrive.search.ask import answer_question, question_trace
from ffdrive.search.benchmark import run_benchmark
from ffdrive.engines.embeddings.hashing import HashEmbedder
from ffdrive.search.vectors import embed_pending
from ffdrive.storage.inventory import Inventory
from ffdrive.core.models import LinkedSentence, ScreenKind, Sentence, SlideSpan
from ffdrive.ollama_client import OllamaDecision, OllamaWriter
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
                     engines=speaking(embeddings=HashEmbedder()), index_target=os_target,
                     decision=OllamaDecision(url=NOWHERE),
                     writer=OllamaWriter(url=NOWHERE))
    with TestClient(app, base_url="http://127.0.0.1") as client:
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


@pytest.mark.slow
def test_nimble_supports_answer_is_a_probability_that_separates_clear_cases():
    decision = OllamaDecision(url="http://127.0.0.1:11434")
    passages = "[1] Roadmap.pdf, page 2: Launch plan. The launch moves to the second quarter."
    question = {"supports_answer": {"type": "noul", "instructions": "Do these passages contain what is needed "
                                                                     "to answer the question?"}}
    supported = decision.decide(f"Question: When does the launch move?\nPassages:\n{passages}", question)
    unrelated = decision.decide(f"Question: What is the office address?\nPassages:\n{passages}", question)
    high, low = supported["supports_answer"]["noul"], unrelated["supports_answer"]["noul"]
    assert 0 <= low < 0.65 <= high <= 1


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
    from ffdrive.ollama_client import AnswersUnavailable

    class Down:
        def decide(self, state, questions):
            raise AnswersUnavailable("Answers are not available: start Ollama (ollama serve).")

    doc(cat, make_deck(tmp_path / "Roadmap.pdf", ["Kickoff", "Launch plan: the launch moves to the second quarter"]))
    ready(cat, os_target, tmp_path)
    with pytest.raises(AnswersUnavailable, match="ollama serve"):
        run_benchmark(cat, os_target, HashEmbedder(), FIXTURES / "benchmark_smoke.jsonl", decision=Down(),
                      writer=fake_writer("unused"))
