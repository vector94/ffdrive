"""Finding faces in a picture, with OpenCV's Haar cascade."""

from __future__ import annotations

from functools import cache

import cv2
import numpy as np


@cache
def _cascade() -> cv2.CascadeClassifier:
    return cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


def haar_faces(image_bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Face boxes as (x, y, width, height)."""
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    return [tuple(int(v) for v in box) for box in _cascade().detectMultiScale(grey, 1.2, 5)]
