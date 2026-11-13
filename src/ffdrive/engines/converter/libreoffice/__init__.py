"""Today's converter: LibreOffice."""

from __future__ import annotations

from ffdrive.engines.converter.interface import OfficeConverter
from ffdrive.engines.converter.libreoffice.convert import LibreOffice


def create(options: dict) -> OfficeConverter:
    """Today's converter. It takes no options."""
    return LibreOffice()
