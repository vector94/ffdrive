"""Reading text from pictures: what every OCR engine does.

The plain reading is what matching compares, so one slide reads the same every time. The close reading is done once
for a new slide: its words read more carefully, and the share of what is drawn on it that they leave out (a diagram,
a picture, or text too small to read), from which a slide counts as partly read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np


@dataclass(frozen=True)
class Reading:
    text: str  # the words read clearly, one line of the slide per line
    unread_share: float  # of what is drawn on the slide, the share those words leave out, from 0 to 1


class OcrEngine(Protocol):
    def read(self, picture: np.ndarray) -> str:
        """The words read with confidence on a BGR picture, one line of it per line; "" when there are none."""
        ...

    def read_closely(self, picture: np.ndarray) -> Reading:
        """The words read more carefully, and the share of what is drawn that they leave out."""
        ...
