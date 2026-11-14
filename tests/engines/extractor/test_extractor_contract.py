"""What every extractor engine must do: report its status cleanly, and raise ExtractorUnavailable when its
model server cannot be reached."""

import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.extractor.interface import ExtractorUnavailable


@pytest.fixture(params=available("extractor"))
def extractor(request):
    return load("extractor", Settings({**DEFAULT_ENGINES, "extractor": request.param}, {}))


def test_todays_extractor_is_there():
    assert DEFAULT_ENGINES["extractor"] in available("extractor")


def test_an_unreachable_extractor_says_so_and_raises_extractor_unavailable(extractor):
    ok, message = extractor.status()
    assert ok is False and message.startswith("Extractor is not available")
    with pytest.raises(ExtractorUnavailable):
        extractor.extract("Radio 4490 contains RF power module PA-20.", exact_codes=["4490", "pa20"])
