"""Where people are in a picture: OpenCV's face finder, YuNet (else the Haar cascade), in place of the original's
MediaPipe person segmentation. Each face marks its head and the body below it, so the share of the picture a person
covers stays close to what MediaPipe measured. The class keeps the original's name and methods, so the workers call it
as they did; the rest of the code only counts the marked pixels (class > 0)."""

from __future__ import annotations

from pathlib import Path
from typing import Self

import cv2
import numpy as np

FACE, BODY = 3, 4  # MediaPipe's class numbers for face skin and for clothes
YUNET_MIN_SCORE = 0.7


def silhouette_from_faces(shape: tuple[int, int], faces: list[tuple[int, int, int, int]]) -> np.ndarray:
    """A class map of `shape` (height, width) for these face boxes (x, y, width, height): the head is the face grown a
    little, the body is three faces wide, from the chin down to at most six faces lower, cut at the picture's edge."""
    h, w = shape
    people = np.zeros((h, w), dtype=np.uint8)
    for x, y, fw, fh in faces:
        people[_clip(y + fh, h):_clip(y + 7 * fh, h), _clip(x - fw, w):_clip(x + 2 * fw, w)] = BODY
        people[_clip(y - 0.3 * fh, h):_clip(y + fh, h), _clip(x - 0.2 * fw, w):_clip(x + 1.2 * fw, w)] = FACE
    return people


def _clip(value: float, limit: int) -> int:
    return int(min(max(value, 0), limit))


class SilhouetteOperator:
    """`tflite_path` is now the YuNet face model (the name is the original's); without it the Haar cascade is used."""

    def __init__(self, tflite_path: Path, *, allow_download: bool = True) -> None:
        self._model = Path(tflite_path)  # nothing is ever downloaded: the face model ships with the engine
        self._yunet: cv2.FaceDetectorYN | None = None
        self._haar: cv2.CascadeClassifier | None = None

    def load(self) -> Self:
        if self._yunet is None and self._haar is None:
            if self._model.is_file():
                self._yunet = cv2.FaceDetectorYN.create(str(self._model), "", (320, 320), YUNET_MIN_SCORE)
            else:
                self._haar = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        return self

    def faces(self, image_bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        """The face boxes in the picture, as (x, y, width, height)."""
        self.load()
        h, w = image_bgr.shape[:2]
        if self._yunet is not None:
            self._yunet.setInputSize((w, h))
            _, found = self._yunet.detect(image_bgr)
            return [] if found is None else [tuple(int(v) for v in face[:4]) for face in found]
        grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        return [tuple(int(v) for v in box) for box in self._haar.detectMultiScale(grey, 1.2, 5)]

    def segment_categories(self, image_bgr: np.ndarray) -> np.ndarray:
        """A uint8 map (H, W): 0 where no one is, FACE and BODY where a person is."""
        h, w = image_bgr.shape[:2]
        if h == 0 or w == 0:
            return np.zeros((h, w), dtype=np.uint8)
        return silhouette_from_faces((h, w), self.faces(image_bgr))

    def close(self) -> None:
        self._yunet = self._haar = None

    def __enter__(self) -> Self:
        return self.load()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
