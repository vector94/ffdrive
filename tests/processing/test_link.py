from ffdrive.processing.link import link, merge_adjacent
from ffdrive.core.models import ScreenKind, Sentence, SlideSpan

S, SP = ScreenKind.SLIDE, ScreenKind.SPEAKER_ONLY


def test_a_sentence_goes_to_the_slide_it_overlaps_most():
    spans = [SlideSpan(1, S, 0, 10), SlideSpan(2, S, 10, 20)]
    assert link([Sentence(8.0, 13.0, "x")], spans)[0].slide_id == 2


def test_equal_overlap_goes_to_the_earlier_slide():
    spans = [SlideSpan(1, S, 0, 10), SlideSpan(2, S, 10, 20)]
    assert link([Sentence(9.0, 11.0, "x")], spans)[0].slide_id == 1


def test_speaker_only_and_no_pictures_give_no_slide():
    assert link([Sentence(1, 2, "x")], [SlideSpan(None, SP, 0, 10)])[0].slide_id is None
    assert link([Sentence(1, 2, "x")], [])[0].slide_id is None


def test_pieces_of_one_slide_are_joined_again():
    spans = [SlideSpan(3, S, 0, 120), SlideSpan(3, S, 120, 240), SlideSpan(4, S, 240, 250)]
    assert merge_adjacent(spans) == [SlideSpan(3, S, 0, 240), SlideSpan(4, S, 240, 250)]


def test_separate_showings_stay_separate():
    spans = [SlideSpan(3, S, 0, 10), SlideSpan(4, S, 10, 20), SlideSpan(3, S, 20, 30)]
    assert merge_adjacent(spans) == spans


def test_a_sentence_with_no_length_goes_to_the_slide_on_screen_then():
    spans = [SlideSpan(1, S, 0, 10), SlideSpan(2, S, 10, 20)]
    assert link([Sentence(14.2, 14.2, "Sorry.")], spans)[0].slide_id == 2
