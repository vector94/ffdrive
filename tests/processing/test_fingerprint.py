import cv2
import numpy as np

from ffdrive.processing.fingerprint import hamming, phash_of


def test_identical_pictures_have_distance_zero():
    img = np.full((720, 960, 3), 255, np.uint8)
    cv2.putText(img, "Launch plan", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
    assert hamming(phash_of(img), phash_of(img.copy())) == 0


def test_hamming_counts_differing_bits():
    assert hamming(0b1011, 0b0001) == 2 and hamming(2**63, 0) == 1
