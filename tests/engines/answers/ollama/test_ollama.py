"""Today's answer models, in Ollama: the decision model, with the real Ollama on this laptop."""
import pytest

from ffdrive.engines.answers.ollama import OllamaDecision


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
