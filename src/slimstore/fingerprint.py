"""Picture fingerprints that stay nearly the same when a picture changes slightly."""

from __future__ import annotations

import cv2
import imagehash
import numpy as np
from PIL import Image


def phash_of(image_bgr: np.ndarray) -> int:
    """The 64-bit perceptual hash of a BGR picture, as an integer."""
    rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    return int(str(imagehash.phash(Image.fromarray(rgb))), 16)


def hamming(a: int, b: int) -> int:
    """How many bits differ between two fingerprints."""
    return (a ^ b).bit_count()
