"""What every search index must do, whichever it is: find what was written, by its words, only for whoever may open it,
and forget what was removed."""
import pytest

from decks import make_deck
from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.search_index.interface import SearchFilters
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.documents import document_for


@pytest.fixture(params=available("search_index"))
def index(request):
    if request.param == "opensearch":
        return request.getfixturevalue("os_target")  # the test run's own index, emptied: never the real one
    return load("search_index", Settings({**DEFAULT_ENGINES, "search_index": request.param}, {}))


def test_todays_search_index_is_there():
    assert DEFAULT_ENGINES["search_index"] in available("search_index")


def test_a_search_index_finds_what_was_written_for_whoever_may_open_it(index, cat, tmp_path):
    pdf = make_deck(tmp_path / "Plan.pdf", ["Launch plan for the radio", "Budget review for quarter two"])
    launch, budget = cat.pieces_of(cat.get_slide(add_pdf(cat, pdf)[0]).origin_source_id)
    index.ensure()
    assert index.write({piece.id: document_for(cat, piece.id) for piece in (launch, budget)}) == {}
    index.refresh()
    found = index.query("launch plan", None, ["*"], SearchFilters(), 10)
    assert [piece_id for piece_id, _ in found][:1] == [launch.id]
    assert index.query("launch plan", None, ["hr"], SearchFilters(), 10) == []  # it is open to everyone only
    index.write({launch.id: None})
    index.refresh()
    assert launch.id not in [piece_id for piece_id, _ in index.query("launch plan", None, ["*"], SearchFilters(), 10)]
