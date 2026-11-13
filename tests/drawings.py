"""Pictures drawn for tests: a slide with lines of text on it, and a slide with black bars around it."""

import cv2
import numpy as np


def picture(*lines):
    img = np.full((360, 480, 3), 255, np.uint8)
    for n, line in enumerate(lines):
        cv2.putText(img, line, (20, 50 + 50 * n), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    return img


def letterboxed_title_slide():
    img = np.zeros((720, 1280, 3), np.uint8); img[:, 160:1120] = 255
    cv2.putText(img, "Title only", (300, 380), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    return img
