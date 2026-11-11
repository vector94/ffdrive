import shutil

import pymupdf
import pytest

from samples import VERSION, SampleSet, make_samples


@pytest.fixture(scope="session")
def samples(request) -> SampleSet:
    """The generated sample files, cached between test runs in pytest's cache folder."""
    if not shutil.which("ffmpeg") or not shutil.which("say"):
        pytest.skip("the sample files need ffmpeg and macOS 'say'")
    return make_samples(request.config.cache.mkdir(f"slimstore-samples-v{VERSION}"))


@pytest.fixture
def locked_pdf(samples, tmp_path):
    """Roadmap.pdf saved with AES-256 and a password needed to open it."""
    path = tmp_path / "Locked roadmap.pdf"
    with pymupdf.open(samples.pdf) as doc:
        doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    return path
