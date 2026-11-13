"""Making a file smaller in place, for clean-up's level C: what every way of shrinking does.

Shared, whichever engine runs: what is proposed and at which size (cleanup/propose.py), the checks before anything
changes, the bin, and putting the smaller file in the original's place (cleanup/carry.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol


class CannotDowngrade(Exception):
    """The file cannot be brought to the level asked for, or what was made did not pass its check. `reason` says
    why, for people."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Shrinker(Protocol):
    def can_shrink(self, kind: str, suffix: str) -> bool:
        """Whether it can shrink a file of this kind (recording, image or pdf) with this ending, such as ".mp4"."""

    def smaller(self, kind: Literal["recording", "image", "pdf"], source: Path, dest: Path, target: int) -> None:
        """Write to `dest` a smaller version of `source` at `target` (a recording's height, a picture's shorter side,
        the largest picture in a PDF), and check it. `source` is never changed. Raises CannotDowngrade."""
