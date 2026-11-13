"""The planner asks Ollama when it can, and plans from the picture and the sound alone when it cannot."""
import pytest

from fake_ollama import NOTHING_LISTENS, ollama  # noqa: F401  (ollama is a fixture)
from ffdrive.engines.video.shotdecider.lab.contracts.config import AIRuntimeConfig, AssetPaths
from ffdrive.engines.video.shotdecider.lab.utils.io import probe_media
from ffdrive.engines.video.shotdecider.lab.workers import profile_worker


@pytest.fixture(scope="module")
def preview(samples):
    """The real look at the sample talk, made once: these tests are about the language model."""
    return profile_worker._run_stratified_visual_preview(samples.video, probe_media(samples.video),
                                                         AssetPaths().mediapipe_tflite_path)


@pytest.fixture
def plan_of(samples, tmp_path, preview, monkeypatch):
    monkeypatch.setattr(profile_worker, "_run_stratified_visual_preview", lambda *a, **kw: preview)
    monkeypatch.setattr(profile_worker, "should_invoke_semantic_llm", lambda aud: True)  # as for a talk with speech

    def plan(runtime: AIRuntimeConfig):
        return profile_worker.build_execution_plan(samples.video, paths=AssetPaths(root=tmp_path), runtime=runtime,
                                                   force_recompute=True)[2]
    return plan


def test_the_planner_asks_ollama_when_it_has_the_model(plan_of, ollama):
    url, asked = ollama
    assert plan_of(AIRuntimeConfig(ollama_url=url)).semantic_source == "llm_grounded"
    assert asked and asked[0]["model"] == "llama3.1:8b" and asked[0]["format"] == "json"


def test_the_planner_goes_on_without_ollama(plan_of):
    assert plan_of(AIRuntimeConfig(ollama_url=NOTHING_LISTENS)).semantic_source == "disabled_no_llm"


def test_the_planner_goes_on_when_ollama_stops_answering(plan_of, monkeypatch):
    monkeypatch.setattr(profile_worker, "llm_ready", lambda url, model: True)  # it was there when first asked
    assert plan_of(AIRuntimeConfig(ollama_url=NOTHING_LISTENS)).semantic_source == "disabled_no_llm"
