"""Keeping pictures: a slide's picture, kept whole, and a speaker's small thumbnail."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

THUMBNAIL_WIDTH = 320


def save_picture(image_bgr: np.ndarray, slides_dir: Path, slide_id: int) -> Path:
    """Keep a slide's picture as a lossless WebP named after the slide, and give its path."""
    slides_dir.mkdir(parents=True, exist_ok=True)
    path = slides_dir / f"{slide_id}.webp"
    Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)).save(path, format="WEBP", lossless=True)
    return path


def save_thumbnail(image_bgr: np.ndarray, path: Path, width: int = THUMBNAIL_WIDTH) -> Path:
    """A small WebP of the picture, keeping its proportions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w = image_bgr.shape[:2]
    small = cv2.resize(image_bgr, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
    Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)).save(path, format="WEBP", quality=80)
    return path
