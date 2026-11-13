"""The shotdecider engine in ffdrive: what it hands back from a real recording, how it takes what was said, and how it
goes on when Ollama is not there."""
from types import SimpleNamespace

import numpy as np
import pytest

from fake_ollama import NOTHING_LISTENS
from ffdrive.core.models import Sentence
from ffdrive.core.probe import probe_media
from ffdrive.engines import Engines
from ffdrive.engines.video.pepper import create
from ffdrive.engines.video.pepper.lab.utils.ai.llama_op import llm_ready

SAID = [Sentence(15.0, 18.0, "The launch moves to the second quarter."), Sentence(53.0, 55.0, "Thank you, any questions?")]
DECK_WORDS = ("kickoff", "launch", "budget", "questions")


def run(engine, video, work, speech=()):
    info = probe_media(video)
    progress, events = [], []
    capture = engine.capture(video, duration_s=info.duration_s, work=work, ocr=Engines().ocr,
                             progress=lambda fraction, text: progress.append(fraction),
                             log=lambda event, message, data: events.append((event, message, data)), speech=speech)
    return SimpleNamespace(capture=capture, shown=list(capture.shown), progress=progress, events=events,
                           duration_s=info.duration_s)


@pytest.fixture(scope="module")
def talk(samples, tmp_path_factory):
    """The sample talk, with what was said, on an engine whose Ollama is not there."""
    return run(create({"url": NOTHING_LISTENS}), samples.video, tmp_path_factory.mktemp("work"), SAID)


def test_the_slides_of_a_talk_come_back_with_their_words(talk):
    assert talk.shown and all(item.kind == "slide" for item in talk.shown)
    assert all(0 <= item.start_s < item.end_s <= talk.duration_s + 0.01 for item in talk.shown)
    assert all(a.end_s <= b.start_s for a, b in zip(talk.shown, talk.shown[1:]))  # in time order, never overlapping
    assert all(item.picture.dtype == np.uint8 and item.picture.ndim == 3 for item in talk.shown)
    words = " ".join(item.text or "" for item in talk.shown).lower()
    assert sum(word in words for word in DECK_WORDS) >= 2  # read from at least two of the deck's pages


def test_progress_runs_from_start_to_end_and_each_decision_is_logged(talk):
    assert talk.progress[0] == 0.0 and talk.progress[-1] == 1.0 and talk.progress == sorted(talk.progress)
    events = {event for event, _, _ in talk.events}
    assert {"speech", "plan", "candidates", "kept"} <= events
    assert all(isinstance(message, str) and isinstance(data, dict) for _, message, data in talk.events)


def test_what_was_said_is_taken_from_ffdrive(talk):
    [(_, message, data)] = [entry for entry in talk.events if entry[0] == "speech"]
    assert data == {"sentences": 2, "source": "ffdrive_transcript"}


def test_without_ollama_it_plans_from_the_picture_and_the_sound(talk):
    [(_, message, data)] = [entry for entry in talk.events if entry[0] == "planner"]
    assert "without the language model" in message and data["url"] == NOTHING_LISTENS
    [(_, _, plan)] = [entry for entry in talk.events if entry[0] == "plan"]
    assert plan["semantic_source"] != "llm_grounded"


def test_the_motion_share_is_a_share(talk):
    assert 0 <= talk.capture.motion_share <= 1


def test_the_options_choose_the_model_the_server_and_whether_to_ask_it():
    engine = create({"llm_model": "gemma4:e4b-it-qat", "url": "http://elsewhere:11434/", "use_llm": False})
    assert (engine.runtime.llm_model, engine.runtime.ollama_url, engine.use_llm) == \
        ("gemma4:e4b-it-qat", "http://elsewhere:11434", False)


def test_without_options_it_asks_llama_on_this_laptops_ollama(monkeypatch):
    monkeypatch.delenv("FFDRIVE_OLLAMA_URL", raising=False)
    engine = create({})
    assert (engine.runtime.llm_model, engine.runtime.ollama_url, engine.use_llm) == \
        ("llama3.1:8b", "http://127.0.0.1:11434", True)


def test_the_ollama_address_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("FFDRIVE_OLLAMA_URL", "http://gpu-box:11434/")
    assert create({}).runtime.ollama_url == "http://gpu-box:11434"


def test_an_empty_model_or_an_address_that_is_not_http_is_refused():
    with pytest.raises(ValueError, match="the language model needs a name"):
        create({"llm_model": "   "})
    for bad in ("ftp://elsewhere:11434", "elsewhere:11434", ""):
        with pytest.raises(ValueError, match="Ollama's address must start with http:// or https://"):
            create({"url": bad})


@pytest.mark.slow
def test_with_ollama_the_planner_is_grounded_by_the_language_model(samples, tmp_path):
    engine = create({"url": "http://127.0.0.1:11434"})  # the real Ollama on this laptop
    if not llm_ready(engine.runtime.ollama_url, engine.runtime.llm_model):
        pytest.skip(f"Ollama with {engine.runtime.llm_model} is not running here")
    result = run(engine, samples.video, tmp_path, SAID)
    [(_, _, plan)] = [entry for entry in result.events if entry[0] == "plan"]
    assert plan["semantic_source"] == "llm_grounded" and result.shown
