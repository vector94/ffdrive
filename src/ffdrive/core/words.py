"""Comparing texts word by word: what matching, versions and search use, whichever engine read the words."""

from __future__ import annotations

import re
from collections import Counter

_WORD = re.compile(r"[a-z0-9]+")
MIN_WORDS = 3  # with fewer words on either side, only identical words count as the same
SAME_SHARE = 0.85  # share of words two texts must have in common to be the same
UNREAD_FLAG = 0.3  # share of a slide's drawn lines outside the words read, from which it counts as partly read


def words_of(text: str) -> list[str]:
    """Lowercase words and numbers, in order."""
    return _WORD.findall(text.lower())


def _is_number(word: str) -> bool:
    """A word with a digit and at most 3 letters, such as 120, q1, 120k or fy2025. A longer word with a
    digit in it is a reading slip, such as "2econd" for "second", and counts as a word."""
    return any(c.isdigit() for c in word) and sum(c.isalpha() for c in word) <= 3


def numbers_conflict(a: str, b: str) -> bool:
    """Whether each text has a number the other lacks, as "Quarter 1 ... 120" and "Quarter 2 ... 150" do.
    When only one side lacks a number, the reading missed it ("Ethernet IEEE" for "Ethernet IEEE 802.3")."""
    na = Counter(w for w in words_of(a) if _is_number(w))
    nb = Counter(w for w in words_of(b) if _is_number(w))
    return bool(na - nb) and bool(nb - na)


def words_in_common(a: str, b: str) -> float | None:
    """The share of words two texts have in common, from 0 to 1, repeats counted; None when either has no words."""
    wa, wb = words_of(a), words_of(b)
    if not wa or not wb:
        return None
    return 2 * sum((Counter(wa) & Counter(wb)).values()) / (len(wa) + len(wb))


def same_words(a: str, b: str) -> bool | None:
    """Whether two texts are the same slide's words, allowing for a few reading slips.

    Numbers must not conflict, so "Q1 ... 120k" and "Q2 ... 150k" are different. When either text has
    fewer than 3 words, different words mean different slides, and the same words give no answer (None):
    then the fingerprints decide.
    """
    wa, wb = words_of(a), words_of(b)
    if numbers_conflict(a, b):
        return False
    if len(wa) < MIN_WORDS or len(wb) < MIN_WORDS:
        return None if Counter(wa) == Counter(wb) else False
    return words_in_common(a, b) >= SAME_SHARE
