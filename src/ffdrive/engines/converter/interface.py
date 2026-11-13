"""Turning an Office file into a PDF: what every converter engine does.

Shared, whichever engine runs: reading the PDF's pages, and, for a deck the converter cannot draw, drawing each slide
from its text instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class ConversionFailed(Exception):
    """The file could not be turned into a PDF. `reason` says why, in a few words a person can read."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class OfficeConverter(Protocol):
    def available(self) -> bool:
        """Whether it can run on this laptop, such as whether its program is installed."""
        ...

    def to_pdf(self, source: Path, folder: Path, *, hidden_slides: bool = False) -> Path:
        """`source` (a .docx, .xlsx, .pptx, .odt or .odp file) as a PDF inside `folder`, a folder of its own to write
        in; a deck's hidden slides too when asked. It never changes `source` and never reaches the network. Raises
        ConversionFailed."""
        ...
