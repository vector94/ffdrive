"""What every converter must do, whichever it is: turn an Office file into a PDF in the folder given, or say why not."""
import os

import pymupdf
import pytest

from ffdrive.core.settings import DEFAULT_ENGINES, Settings
from ffdrive.engines import available, load
from ffdrive.engines.converter.interface import ConversionFailed


@pytest.fixture(params=available("converter"))
def converter(request):
    return load("converter", Settings({**DEFAULT_ENGINES, "converter": request.param}, {}))


def test_todays_converter_is_there():
    assert DEFAULT_ENGINES["converter"] in available("converter")


def test_a_converter_says_whether_it_can_run(converter):
    assert isinstance(converter.available(), bool)


def test_a_converter_turns_a_document_into_a_pdf_in_the_folder_given(converter, documents, tmp_path):
    if not converter.available():
        pytest.skip("this converter cannot run here")
    pdf = converter.to_pdf(documents.files[".docx"], tmp_path)
    assert pdf.is_relative_to(tmp_path)
    with pymupdf.open(pdf) as doc:
        assert doc.page_count >= 1


def test_a_converter_refuses_a_file_that_is_not_what_it_says(converter, tmp_path):
    if not converter.available():
        pytest.skip("this converter cannot run here")
    noise = tmp_path / "noise.docx"
    noise.write_bytes(os.urandom(4096))
    (tmp_path / "work").mkdir()
    with pytest.raises(ConversionFailed):
        converter.to_pdf(noise, tmp_path / "work")
