"""shotdecider's model wrappers, made with what this laptop has: Tesseract for words, OpenCV's face finder for people,
Ollama for the planner."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.utils.ai.llama_op import LlamaOperator, LlmUnavailable, llm_ready
from ffdrive.engines.video.shotdecider.lab.utils.ai.mediapipe_op import SilhouetteOperator, silhouette_from_faces
from ffdrive.engines.video.shotdecider.lab.utils.ai.ocr_op import OcrOperator

from fake_ollama import NOTHING_LISTENS, ollama  # noqa: F401  (ollama is a fixture)


def slide_with(text: str) -> np.ndarray:
    picture = np.full((540, 960, 3), 255, np.uint8)
    cv2.putText(picture, text, (60, 280), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 4, cv2.LINE_AA)
    return picture


def test_ocr_reads_a_line_with_its_box():
    boxes = OcrOperator().detect_and_read(slide_with("Quarterly results"))
    [line] = [box for box in boxes if "Quarterly" in box.text]
    x0, y0, x1, y1 = line.norm_box
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < 280 / 540 < y1 <= 1  # around the line drawn at 280 of 540
    assert line.pixel_box == (round(x0 * 960), round(y0 * 540), round(x1 * 960), round(y1 * 540))
    assert 0 < line.confidence <= 1


def test_ocr_of_an_empty_or_blank_picture_finds_nothing():
    assert OcrOperator().detect_and_read(np.zeros((0, 0, 3), np.uint8)) == ()
    assert OcrOperator().detect_and_read(np.full((200, 300, 3), 255, np.uint8)) == ()


def test_a_face_marks_the_head_and_the_body_below_it():
    people = silhouette_from_faces((720, 1280), [(600, 100, 80, 100)])
    assert people.shape == (720, 1280) and people.dtype == np.uint8
    assert people[150, 640] > 0 and people[400, 640] > 0  # the face, and the body under it
    assert people[150, 100] == 0 and people[50, 1200] == 0  # far from the person
    assert 0 < (people > 0).mean() < 0.3


def test_no_face_means_no_person():
    assert not silhouette_from_faces((720, 1280), []).any()


def test_the_face_finder_runs_on_a_picture_with_no_one_in_it():
    with SilhouetteOperator(AssetPaths().mediapipe_tflite_path) as people:
        assert not people.segment_categories(np.full((360, 640, 3), 255, np.uint8)).any()


def test_the_face_model_ships_with_the_engine():
    assert AssetPaths().mediapipe_tflite_path.is_file()


def test_the_planner_asks_ollama_and_gets_json_back(ollama):
    url, asked = ollama
    with LlamaOperator(Path("unused.gguf"), AIRuntimeConfig(llm_model="llama3.1:8b", ollama_url=url)) as llm:
        assert llm.generate_json("system", "user", max_tokens=100, temperature=0.1) == {"chapters": []}
        assert llm.generate_text("system", "user") == "A talk about the roadmap."
    first = asked[0]
    assert first["model"] == "llama3.1:8b" and first["format"] == "json" and first["stream"] is False
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert first["options"]["temperature"] == 0.1 and first["options"]["num_predict"] == 100
    assert "format" not in asked[1]


def test_ollama_is_ready_only_when_it_has_the_model(ollama):
    url, _ = ollama
    assert llm_ready(url, "llama3.1:8b") and llm_ready(url, "llama3.1:8b ")
    assert not llm_ready(url, "gemma4:e4b-it-qat")
    assert not llm_ready(NOTHING_LISTENS, "llama3.1:8b")


def test_an_ollama_that_cannot_be_reached_says_so():
    with pytest.raises(LlmUnavailable, match="cannot reach Ollama"):
        LlamaOperator(Path("unused.gguf"), AIRuntimeConfig(ollama_url=NOTHING_LISTENS)).generate_text("s", "u")
