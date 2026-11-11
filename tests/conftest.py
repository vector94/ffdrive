import shutil

import pytest

from samples import VERSION, SampleSet, make_samples


@pytest.fixture(scope="session")
def samples(request) -> SampleSet:
    """The generated sample files, cached between test runs in pytest's cache folder."""
    if not shutil.which("ffmpeg") or not shutil.which("say"):
        pytest.skip("the sample files need ffmpeg and macOS 'say'")
    return make_samples(request.config.cache.mkdir(f"slimstore-samples-v{VERSION}"))
