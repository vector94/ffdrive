"""What every pair of answer models must do, whichever it is: say whether it can answer, and when it cannot, refuse
with AnswersUnavailable instead of failing some other way. The tests' guard points the models at a port nothing
listens on."""
import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.answers.interface import AnswersUnavailable


@pytest.fixture(params=available("answers"))
def answers(request):
    return load("answers", Settings({**DEFAULT_ENGINES, "answers": request.param}, {}))


def test_todays_answer_models_are_there():
    assert DEFAULT_ENGINES["answers"] in available("answers")


def test_answer_models_that_cannot_be_reached_say_so_and_how_to_start_them(answers):
    ok, message = answers.status()
    assert ok is False and message.startswith("Answers are not available")
    with pytest.raises(AnswersUnavailable):
        answers.decision.decide("Plan: the budget is 120 thousand euro.", {"q": {"question": "Is a budget given?"}})
    with pytest.raises(AnswersUnavailable):
        answers.writer.write("Answer briefly.", "What is the budget?")
