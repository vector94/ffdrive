"""Tesseract: reading the words on a picture, plainly, and closely at double size."""

from __future__ import annotations

import cv2
import numpy as np
import pytesseract

from ffdrive.engines.ocr.interface import Reading

MIN_CONFIDENCE = 60  # Tesseract's confidence, 0 to 100: slide text reads at 85-96, junk read from drawings far lower


def _dark_canvas_lifted(image_bgr: np.ndarray) -> np.ndarray:
    """Lift foreground text/strokes on a dark canvas onto a clean `[0..255]` intensity map without H.264 noise."""
    val = (image_bgr if image_bgr.ndim == 2 else np.max(image_bgr, axis=2)).astype(np.float32)
    bg = float(np.percentile(val, 30)) + 4.0
    hi = max(bg + 60.0, float(np.percentile(val, 99.5)))
    fg = np.clip((val - bg) * (255.0 / (hi - bg)), 0.0, 255.0)
    return (np.power(fg / 255.0, 0.72) * 255.0).astype(np.uint8)


def _image_to_data(rgb: np.ndarray, config: str = "") -> dict:
    if config:
        return pytesseract.image_to_data(rgb, lang="eng", config=config, output_type=pytesseract.Output.DICT)
    return pytesseract.image_to_data(rgb, lang="eng", output_type=pytesseract.Output.DICT)


def _confident_text(data: dict, *, require_alnum: bool = True) -> str:
    lines: dict[tuple[int, int, int], list[str]] = {}
    for word, conf, block, paragraph, line in zip(
        data["text"], data["conf"], data["block_num"], data["par_num"], data["line_num"]
    ):
        w = word.strip()
        if w and float(conf) >= MIN_CONFIDENCE and (not require_alnum or any(c.isalnum() for c in w)):
            lines.setdefault((block, paragraph, line), []).append(w)
    return "\n".join(" ".join(words) for words in lines.values())


def ocr_text(image_bgr: np.ndarray) -> str:
    """The words Tesseract reads with confidence on a picture, in English, one line of the slide per line.

    A drawing or a diagram is read as junk ("Tae", "EMER 4") that changes from one picture to the next;
    leaving out the words Tesseract is unsure of keeps the text of one slide the same every time.
    """
    if image_bgr is None or image_bgr.size == 0:
        return ""
    if image_bgr.ndim == 2:
        image_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    h, w = image_bgr.shape[:2]
    if min(h, w) < 24:
        return _confident_text(_image_to_data(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)), require_alnum=False)

    scale = min(2.5, 900.0 / h) if h < 720 else 1.0
    work = (
        cv2.resize(image_bgr, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_CUBIC)
        if scale > 1.05
        else image_bgr
    )
    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    if float(np.median(gray)) < 75.0 and int(gray.max()) - int(gray.min()) >= 24:
        lifted = _dark_canvas_lifted(work)
        dark_rgb = cv2.cvtColor(255 - lifted, cv2.COLOR_GRAY2RGB)
        txt = _confident_text(_image_to_data(dark_rgb))
        if len(txt.split()) <= 4 and int((cv2.Canny(lifted, 40, 120) > 0).sum()) >= int(350 * scale):
            sparse = _confident_text(_image_to_data(dark_rgb, "--psm 11"))
            if len(sparse.split()) > len(txt.split()):
                txt = sparse
        if float((gray >= 185).mean()) >= 0.10:
            plain = _confident_text(_image_to_data(cv2.cvtColor(work, cv2.COLOR_BGR2RGB)))
            if len(plain.split()) >= len(txt.split()):
                return plain
        return txt

    return _confident_text(_image_to_data(cv2.cvtColor(work, cv2.COLOR_BGR2RGB)))


# A new slide is read once more, closely: at double size (or up to 1080p for small 360p frames), where small but sharp
# text reads far better.
CLOSE_SCALE = 2
FOOTER_SHARE = 0.15  # the bottom of a slide holds its template (logo, footer): left out of that share
MIN_DRAWN = 200  # edge pixels; with fewer, nothing is drawn worth judging


def _count_confident_words(data: dict) -> int:
    return sum(
        1 for w, c in zip(data["text"], data["conf"])
        if w.strip() and float(c) >= MIN_CONFIDENCE and any(ch.isalnum() for ch in w)
    )


def read_closely(image_bgr: np.ndarray) -> Reading:
    """A slide's words read closely, and how much of what is drawn on it they leave out.

    What is drawn is the slide's edges: lines, shapes and letters alike. Edges inside the box of a word read
    clearly are explained by that word; the rest belong to a diagram, a picture, or text too small or unclear to
    read. Words with no letter or digit, such as "=" or "|", are reading slips on lines, never words.
    """
    if image_bgr is None or image_bgr.size == 0:
        return Reading("", 0.0)
    if image_bgr.ndim == 2:
        image_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    height, width = image_bgr.shape[:2]
    scale = max(float(CLOSE_SCALE), min(3.0, 1080.0 / max(1, height)))
    big = cv2.resize(image_bgr, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_CUBIC)
    gray0 = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    is_dark = float(np.median(gray0)) < 75.0 and int(gray0.max()) - int(gray0.min()) >= 24

    if is_dark:
        lifted0 = _dark_canvas_lifted(image_bgr)
        edges = cv2.Canny(lifted0, 40, 120) > 0
        dark_rgb = cv2.cvtColor(255 - _dark_canvas_lifted(big), cv2.COLOR_GRAY2RGB)
        data = _image_to_data(dark_rgb)
        n_conf = _count_confident_words(data)
        if n_conf <= 4 and int(edges.sum()) >= MIN_DRAWN:
            sparse_data = _image_to_data(dark_rgb, "--psm 11")
            n_sparse = _count_confident_words(sparse_data)
            if n_sparse > n_conf:
                data = sparse_data
                n_conf = n_sparse
        if float((gray0 >= 185).mean()) >= 0.10:
            plain_data = _image_to_data(cv2.cvtColor(big, cv2.COLOR_BGR2RGB))
            if _count_confident_words(plain_data) >= n_conf:
                data = plain_data
                edges = cv2.Canny(gray0, 40, 120) > 0
    else:
        edges = cv2.Canny(gray0, 40, 120) > 0
        data = _image_to_data(cv2.cvtColor(big, cv2.COLOR_BGR2RGB))

    lines: dict[tuple[int, int, int], list[str]] = {}
    explained = np.zeros((height, width), bool)
    for i, word in enumerate(data["text"]):
        word = word.strip()
        if not word or float(data["conf"][i]) < MIN_CONFIDENCE or not any(c.isalnum() for c in word):
            continue
        lines.setdefault((data["block_num"][i], data["par_num"][i], data["line_num"][i]), []).append(word)
        x, y, w, h = (round(data[key][i] / scale) for key in ("left", "top", "width", "height"))
        margin = max(2, h // 3)
        explained[max(0, y - margin):y + h + margin, max(0, x - margin):x + w + margin] = True
    edges[int(height * (1 - FOOTER_SHARE)):, :] = False
    drawn = int(edges.sum())
    share = float((edges & ~explained).sum() / drawn) if drawn >= MIN_DRAWN else 0.0
    return Reading("\n".join(" ".join(words) for words in lines.values()), round(share, 3))
