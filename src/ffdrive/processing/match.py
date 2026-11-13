"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import SlideRecord
from ffdrive.core.words import MIN_WORDS, numbers_conflict, same_words, words_in_common, words_of
from ffdrive.engines import configured
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.processing.fingerprint import hamming, phash_of
from ffdrive.processing.pdfs import render_page
from ffdrive.processing.pictures import save_picture

SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
GEOMETRY_DISTANCE = 22  # wider visual recall for Teams-framed or annotated slides verified by ORB homography
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
NEARLY_IDENTICAL = 0.01  # two pictures of one slide differ in fewer than this share of pixels: the mouse pointer
WARPED_MAX_DIFF = 0.03  # after homography rectification, resampling/codec noise stays below this BT-diff share
MIN_HOMOGRAPHY_INLIERS = 18  # RootSIFT + USAC_MAGSAC inliers required for a windowed or skewed slide match
MIN_ORB_INLIERS = 25
MIN_ORB_INLIER_RATIO = 0.45
MIN_INLIER_AREA_SHARE = 0.08


@dataclass(frozen=True)
class MatchResult:
    slide_id: int
    found: bool  # True when the slide was already in the catalogue
    # Why, for the processing log; left out of ==, which keeps meaning "this slide, found or not". A reason names
    # where the slide came from ("PDF page" or "seen before") and what showed it is the same, or is "new slide".
    reason: str = field(default="new slide", compare=False)
    distance: int | None = field(default=None, compare=False)  # fingerprint bits from the slide matched, or the nearest
    similarity: float | None = field(default=None, compare=False)  # the share of words in common with that slide
    unread_share: float | None = field(default=None, compare=False)  # for a new slide: how much is not in its text


def find_or_add_slide(catalogue: Catalogue, recording_id: int, image_bgr: np.ndarray, text: str, *,
                      slides_dir: Path, ocr: OcrEngine | None = None,
                      data_dir: Path | None = None) -> MatchResult:
    """The catalogue slide this picture shows, or a new slide saved as a lossless WebP; with why, for the log. A new
    slide is read closely by `ocr`, else by the configured OCR engine."""
    eff_data_dir = data_dir or slides_dir.parent
    text_norm = _norm_math(text)
    phash = phash_of(image_bgr)
    nearest: tuple[int, float | None] | None = None  # the closest slide's distance and words in common
    best_deck_waver: tuple[float, int, MatchResult] | None = None
    best_seen_waver: tuple[float, int, SlideRecord, MatchResult] | None = None
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, SEARCH_DISTANCE):  # closest first
        slide = catalogue.get_slide(slide_id)
        similarity = words_in_common(text_norm, _norm_math(slide.text))
        nearest = nearest or (distance, similarity)
        pic_getter = lambda sid=slide_id: _safe_slide_picture(catalogue, sid, eff_data_dir)
        why = _why_same(image_bgr, text, slide, distance, stored_getter=pic_getter)
        if why is None:
            continue
        origin = _origin(catalogue, slide)
        hit = MatchResult(slide_id, True, f"{origin}, {why}", distance, similarity)
        if why == "words wavered, pictures nearly identical":
            stored_p = slide.image_path if (slide.image_path and slide.image_path.exists()) else pic_getter()
            diff_s = _bt_diff_share(
                image_bgr, stored_p, bt_tolerant=slide.page_number is not None, color_sensitive=slide.page_number is None
            )
            if slide.page_number is not None:
                if best_deck_waver is None or diff_s < best_deck_waver[0]:
                    best_deck_waver = (diff_s, slide_id, hit)
            elif best_seen_waver is None or diff_s < best_seen_waver[0]:
                best_seen_waver = (diff_s, slide_id, slide, hit)
            continue
        if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
            # an earlier run stopped before this slide's picture was written: write it now
            catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
        return hit

    if best_deck_waver is not None:
        return best_deck_waver[2]

    geo_deck = _match_geometrically(catalogue, image_bgr, text, phash, ocr=ocr, data_dir=eff_data_dir, only_deck=True)
    if geo_deck is not None:
        return geo_deck

    if best_seen_waver is not None:
        _, w_id, w_slide, w_hit = best_seen_waver
        if w_slide.image_path is None or not w_slide.image_path.exists():
            catalogue.set_slide_image(w_id, save_picture(image_bgr, slides_dir, w_id))
        return w_hit

    geo_seen = _match_geometrically(catalogue, image_bgr, text, phash, ocr=ocr, data_dir=eff_data_dir, only_deck=False)
    if geo_seen is not None:
        return geo_seen

    for slide_id, distance in _fallback_candidates(catalogue, phash, text):  # window chrome or presenter ink
        slide = catalogue.get_slide(slide_id)
        if slide.page_number is None:  # two recording snapshots spotlighting other regions or cards stay apart
            stored = slide.image_path if slide.image_path and slide.image_path.exists() else \
                _safe_slide_picture(catalogue, slide_id, eff_data_dir)
            if _recording_slides_visually_conflict(image_bgr, stored):
                continue
        similarity = words_in_common(text, slide.text)
        why = _why_same_framed_or_inked(catalogue, image_bgr, text, slide, distance)
        if why is None:
            continue
        if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
            catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
        origin = _origin(catalogue, slide)
        return MatchResult(slide_id, True, f"{origin}, {why}", distance, similarity)

    slide_id = catalogue.add_slide(recording_id, phash, text)
    catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
    reading = (ocr or configured().ocr).read_closely(image_bgr)  # once per new slide: its words at double size, and what they leave out
    catalogue.set_reading(slide_id, reading.text, reading.unread_share)
    distance, similarity = nearest or (None, None)
    return MatchResult(slide_id, False, "new slide", distance, similarity, reading.unread_share)


def _safe_slide_picture(catalogue: Catalogue, slide_id: int, data_dir: Path) -> Path | None:
    """Render or locate a stored slide picture, returning None if the origin document is missing or unreadable."""
    from ffdrive.processing.library import slide_picture

    try:
        return slide_picture(catalogue, slide_id, data_dir)
    except Exception:
        return None


def _origin(catalogue: Catalogue, slide: SlideRecord) -> str:
    """Where a slide found again came from, for the log: a PDF's page, a deck's slide, a document/picture, or an earlier recording."""
    if slide.page_number is None:
        return "seen before"
    kind = catalogue.source(slide.origin_source_id).kind
    return {"pptx": "PowerPoint slide", "document": "document page", "image": "picture"}.get(kind, "PDF page")


def _norm_math(text: str) -> str:
    return text.replace("×", "x").replace("−", "-")


def _slide_texts_raw(text: str, page_number: int | None) -> tuple[str, ...]:
    """`text` normalized, plus a variant without a standalone corner `page_number` line when >= 3 words remain."""
    full = _norm_math(text)
    if page_number is None:
        return (full,)
    p_str = str(page_number)
    kept = [ln for ln in full.splitlines() if ln.strip() != p_str]
    if len(kept) < len(full.splitlines()):
        stripped = "\n".join(kept)
        if len(words_of(stripped)) >= 3:
            return (full, stripped)
    return (full,)


def _slide_texts(slide: SlideRecord) -> tuple[str, ...]:
    return _slide_texts_raw(slide.text, slide.page_number)


def _why_same(image_bgr: np.ndarray, text: str, slide: SlideRecord, distance: int, *,
              stored_getter=None) -> str | None:
    """What shows the picture is this slide, or None when it is not."""
    if slide.page_number is None and _recording_slides_visually_conflict(image_bgr, slide.image_path):
        return None
    a_norm = _norm_math(text)
    b_texts = _slide_texts(slide)
    if any(same_words(a_norm, b_norm) is True for b_norm in b_texts):
        return "words agree"
    if same_words(a_norm, b_texts[0]) is None:  # too few words to tell
        return "few words, close fingerprint" if distance <= SURE_DISTANCE else None
    if any(not numbers_conflict(a_norm, b_norm) for b_norm in b_texts):
        if slide.image_path is not None and slide.image_path.exists():
            if _nearly_identical(image_bgr, slide.image_path, color_sensitive=slide.page_number is None):
                return "words wavered, pictures nearly identical"  # the reading wavered; the pictures decide
        elif stored_getter is not None and max(len(words_of(a_norm)), len(words_of(b_texts[0]))) >= 3:
            if _nearly_identical(image_bgr, stored_getter(), bt_tolerant=True):
                return "words wavered, pictures nearly identical"
    return None


def _bt_3ch_map(a_bgr: np.ndarray, b_bgr: np.ndarray, k3: np.ndarray) -> np.ndarray:
    """3-channel max Birchfield-Tomasi subpixel dissimilarity map (`uint8`)."""
    dab = cv2.max(cv2.subtract(a_bgr, cv2.dilate(b_bgr, k3)), cv2.subtract(cv2.erode(b_bgr, k3), a_bgr))
    dba = cv2.max(cv2.subtract(b_bgr, cv2.dilate(a_bgr, k3)), cv2.subtract(cv2.erode(a_bgr, k3), b_bgr))
    both = cv2.max(dab, dba)
    return both if both.ndim == 2 else np.max(both, axis=2)


def _recording_slides_visually_conflict(image_bgr: np.ndarray, stored: Path | None) -> bool:
    """Whether two recording snapshots (`page_number is None`) show different spotlighted regions or drawn cards."""
    if stored is None or not stored.exists() or image_bgr is None or image_bgr.size == 0:
        return False
    other = cv2.imread(str(stored), cv2.IMREAD_COLOR)
    if other is None or other.size == 0:
        return False
    a = cv2.resize(image_bgr, (320, 180), interpolation=cv2.INTER_AREA)
    b = cv2.resize(other, (320, 180), interpolation=cv2.INTER_AREA)
    k3 = np.ones((3, 3), np.uint8)
    va = np.max(a, axis=2)
    vb = np.max(b, axis=2)
    gain_a = cv2.subtract(va, cv2.dilate(vb, k3)) > 26
    gain_b = cv2.subtract(vb, cv2.dilate(va, k3)) > 26
    ga_s = float(gain_a.mean())
    gb_s = float(gain_b.mean())
    if ga_s >= 0.012 and gb_s >= 0.012:
        ya, xa = np.nonzero(gain_a)
        yb, xb = np.nonzero(gain_b)
        shift = float(np.hypot(xa.mean() / 320.0 - xb.mean() / 320.0, ya.mean() / 180.0 - yb.mean() / 180.0))
        if shift >= 0.11:
            return True
    delta = 22 if min(float(np.median(va)), float(np.median(vb))) < 85.0 else 34
    bt_s = float((_bt_3ch_map(a, b, k3) > delta).mean())
    if bt_s >= 0.10:
        return True
    return bt_s >= 0.038 and max(ga_s, gb_s) >= 3.0 * max(0.002, min(ga_s, gb_s))


def _bt_diff_share(
    image_bgr: np.ndarray, stored: Path | None, *, bt_tolerant: bool = False, color_sensitive: bool = False
) -> float:
    """Share of pixels differing by more than `PIXEL_DELTA` (with optional 3x3 subpixel tolerance and BGR chroma)."""
    if stored is None or not stored.exists() or image_bgr.size == 0:
        return 1.0
    other = cv2.imread(str(stored), cv2.IMREAD_COLOR)
    if other is None or other.size == 0:
        return 1.0
    resized = other.shape != image_bgr.shape
    if resized:
        other = cv2.resize(other, (image_bgr.shape[1], image_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    if color_sensitive and image_bgr.ndim == 3 and other.ndim == 3:
        med = min(float(np.median(image_bgr)), float(np.median(other)))
        delta = 24 if med < 75.0 else PIXEL_DELTA
        if not bt_tolerant and not resized:
            return float((np.max(cv2.absdiff(image_bgr, other), axis=2) > delta).mean())
        return float((_bt_3ch_map(image_bgr, other, np.ones((3, 3), np.uint8)) > delta).mean())
    a = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY)
    if not bt_tolerant and not resized:
        return float((np.abs(a.astype(np.int16) - b.astype(np.int16)) > PIXEL_DELTA).mean())
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a.astype(np.int16), b.astype(np.int16)
    d_ab = np.maximum(0, np.maximum(ai - cv2.dilate(b, k3).astype(np.int16), cv2.erode(b, k3).astype(np.int16) - ai))
    d_ba = np.maximum(0, np.maximum(bi - cv2.dilate(a, k3).astype(np.int16), cv2.erode(a, k3).astype(np.int16) - bi))
    return float((np.maximum(d_ab, d_ba) > PIXEL_DELTA).mean())


def _nearly_identical(
    image_bgr: np.ndarray,
    stored: Path | None,
    *,
    max_diff_share: float = NEARLY_IDENTICAL,
    bt_tolerant: bool = False,
    color_sensitive: bool = False,
) -> bool:
    """Whether a picture is the stored picture of a slide up to a few pixels such as the mouse pointer."""
    return _bt_diff_share(image_bgr, stored, bt_tolerant=bt_tolerant, color_sensitive=color_sensitive) < max_diff_share


def _rootsift_features(image_bgr: np.ndarray) -> tuple[tuple[int, int], np.ndarray | None, np.ndarray | None]:
    """RootSIFT keypoint coordinates (in `image_bgr` pixels) and L1-sqrt descriptors."""
    if image_bgr is None or image_bgr.size == 0:
        return (0, 0), None, None
    h, w = image_bgr.shape[:2]
    if h < 32 or w < 32:
        return (h, w), None, None
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    scale = min(1.0, 960.0 / max(w, h))
    work = (cv2.resize(gray, (max(16, round(w * scale)), max(16, round(h * scale))), interpolation=cv2.INTER_AREA)
            if scale < 1.0 else gray)
    sift = cv2.SIFT_create(nfeatures=800)
    kps, des = sift.detectAndCompute(work, None)
    if des is None or len(kps) < MIN_HOMOGRAPHY_INLIERS:
        return (h, w), None, None
    inv_x = w / float(work.shape[1])
    inv_y = h / float(work.shape[0])
    pts = np.array([(kp.pt[0] * inv_x, kp.pt[1] * inv_y) for kp in kps], dtype=np.float32)
    l1 = des / (np.linalg.norm(des, ord=1, axis=1, keepdims=True) + 1e-7)
    desc = np.sqrt(l1).astype(np.float32)
    pts.flags.writeable = False
    desc.flags.writeable = False
    return (h, w), pts, desc


@lru_cache(maxsize=128)
def _cached_slide_rootsift(
    path_str: str, mtime_ns: int, size_bytes: int
) -> tuple[tuple[int, int], np.ndarray | None, np.ndarray | None]:
    img = cv2.imread(path_str, cv2.IMREAD_COLOR)
    if img is None:
        return (0, 0), None, None
    return _rootsift_features(img)


_RENDERED_OCR_CACHE: dict[tuple[str, int, int, str], str] = {}


def _read_rendered_picture(path_str: str, mtime_ns: int, size_bytes: int, reader: OcrEngine) -> str:
    key = (path_str, mtime_ns, size_bytes, f"{type(reader).__module__}.{type(reader).__qualname__}")
    cached = _RENDERED_OCR_CACHE.get(key)
    if cached is not None:
        return cached
    img = cv2.imread(path_str, cv2.IMREAD_COLOR)
    out = _norm_math(reader.read(img)) if img is not None else ""
    if len(_RENDERED_OCR_CACHE) >= 128:
        _RENDERED_OCR_CACHE.pop(next(iter(_RENDERED_OCR_CACHE)))
    _RENDERED_OCR_CACHE[key] = out
    return out


def _high_contrast_diff_pixels(warped_bgr: np.ndarray, stored: Path, fov_mask: np.ndarray) -> int:
    """Count of inner-FOV pixels differing by > 90 gray levels beyond 3x3 subpixel tolerance (< 80 rules out digit swaps)."""
    other = cv2.imread(str(stored), cv2.IMREAD_COLOR)
    if other is None or other.size == 0:
        return 999_999
    if other.shape != warped_bgr.shape:
        other = cv2.resize(other, (warped_bgr.shape[1], warped_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(warped_bgr, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY)
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a.astype(np.int16), b.astype(np.int16)
    dab = np.maximum(0, np.maximum(ai - cv2.dilate(b, k3).astype(np.int16), cv2.erode(b, k3).astype(np.int16) - ai))
    dba = np.maximum(0, np.maximum(bi - cv2.dilate(a, k3).astype(np.int16), cv2.erode(a, k3).astype(np.int16) - bi))
    inner = cv2.erode(fov_mask.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    return int(((np.maximum(dab, dba) > 90) & inner).sum())


def _subset_of_deck_page(warped_bgr: np.ndarray, stored: Path, fov_mask: np.ndarray | None = None) -> bool:
    """Whether `warped_bgr` is an unrevealed or callout-overlay build state of `stored` inside `fov_mask`."""
    if not stored.exists() or warped_bgr.size == 0:
        return False
    other = cv2.imread(str(stored), cv2.IMREAD_COLOR)
    if other is None or other.size == 0:
        return False
    if other.shape != warped_bgr.shape:
        other = cv2.resize(other, (warped_bgr.shape[1], warped_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(warped_bgr, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY)
    valid = (cv2.erode(fov_mask.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
             if fov_mask is not None and fov_mask.shape == a.shape else np.ones_like(a, dtype=bool))
    if int(valid.sum()) < 400:
        return False
    bg = int(np.median(a[valid]))
    drawn_a = (np.abs(a.astype(np.int16) - bg) > PIXEL_DELTA) & valid
    if int(drawn_a.sum()) < 200:
        return False
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a.astype(np.int16), b.astype(np.int16)
    d_ab = np.maximum(0, np.maximum(ai - cv2.dilate(b, k3).astype(np.int16), cv2.erode(b, k3).astype(np.int16) - ai))
    d_ba = np.maximum(0, np.maximum(bi - cv2.dilate(a, k3).astype(np.int16), cv2.erode(a, k3).astype(np.int16) - bi))
    both_diff = float((np.maximum(d_ab, d_ba)[valid] > PIXEL_DELTA).mean())
    if both_diff <= 0.22:
        return True
    if both_diff > 0.35 or float((drawn_a & (d_ab > PIXEL_DELTA)).sum()) / float(drawn_a.sum()) >= 0.02:
        return False
    diff_ba = (d_ba > PIXEL_DELTA) & valid
    return not diff_ba.any() or float((~drawn_a)[diff_ba].mean()) >= 0.95


def _valid_projected_quad(H: np.ndarray, sw: int, sh: int, fw: int, fh: int) -> tuple[np.ndarray, float, float] | None:
    """Return `(Hn, oriented_area, vis_area)` when `H` is orientation-preserving, non-wrapping, sane in aspect, and inside the frame."""
    if abs(float(H[2, 2])) < 1e-6:
        return None
    Hn = H / float(H[2, 2])
    corners_xy = np.array([[0.0, 0.0], [float(sw), 0.0], [float(sw), float(sh)], [0.0, float(sh)]], dtype=np.float64)
    w_c = Hn[2, 0] * corners_xy[:, 0] + Hn[2, 1] * corners_xy[:, 1] + 1.0
    if float(w_c.min()) <= 0.25 or float(w_c.max() / w_c.min()) > 4.0:
        return None

    proj = cv2.perspectiveTransform(corners_xy.reshape(4, 1, 2).astype(np.float32), Hn).reshape(4, 2)
    if not np.all(np.isfinite(proj)):
        return None
    oriented_area = float(cv2.contourArea(proj, oriented=True))
    if oriented_area <= 0.0 or not cv2.isContourConvex(np.round(proj).astype(np.int32)):
        return None
    if not (0.10 * fw * fh <= oriented_area <= 1.50 * fw * fh):
        return None

    # Opposite edges and aspect ratio must stay consistent with a planar slide (rejects degenerate needles)
    edges = [float(np.linalg.norm(proj[(k + 1) % 4] - proj[k])) for k in range(4)]
    if min(edges) < 24.0:
        return None
    if max(edges[0] / edges[2], edges[2] / edges[0]) > 2.5 or max(edges[1] / edges[3], edges[3] / edges[1]) > 2.5:
        return None
    proj_aspect = ((edges[0] + edges[2]) * 0.5) / ((edges[1] + edges[3]) * 0.5)
    src_aspect = sw / float(sh)
    if not (0.40 * src_aspect <= proj_aspect <= 2.50 * src_aspect):
        return None

    frame_quad = np.array([[0, 0], [fw, 0], [fw, fh], [0, fh]], dtype=np.float32)
    vis_area, _ = cv2.intersectConvexConvex(proj, frame_quad)
    if float(vis_area) < 0.75 * oriented_area:
        return None
    return Hn, oriented_area, float(vis_area)


@dataclass(frozen=True)
class _SlideLexIndex:
    source_ref: tuple[tuple[int, int, int | None, str], ...]
    ids: np.ndarray
    phashes: np.ndarray
    is_deck: np.ndarray
    variants: tuple[tuple[Counter[str], ...], ...]
    postings: dict[str, tuple[int, ...]]


_LEX_INDEX_CACHE: dict[int, _SlideLexIndex] = {}


def _get_lex_index(catalogue: Catalogue) -> _SlideLexIndex | None:
    summaries = catalogue.slide_summaries()
    if not summaries:
        return None
    key = id(summaries)
    cached = _LEX_INDEX_CACHE.get(key)
    if cached is not None and cached.source_ref is summaries:
        return cached
    ids = np.array([s[0] for s in summaries], dtype=np.int64)
    phashes = np.array([s[1] for s in summaries], dtype=np.uint64)
    is_deck = np.array([s[2] is not None for s in summaries], dtype=bool)
    variants_list: list[tuple[Counter[str], ...]] = []
    raw_postings: dict[str, list[int]] = {}
    for idx, (_, _, page_num, txt) in enumerate(summaries):
        vc = tuple(Counter(words_of(bt)) for bt in _slide_texts_raw(txt, page_num))
        variants_list.append(vc)
        seen_toks: set[str] = set()
        for cnt in vc:
            for tok in cnt:
                if tok not in seen_toks:
                    seen_toks.add(tok)
                    raw_postings.setdefault(tok, []).append(idx)
    built = _SlideLexIndex(
        source_ref=summaries,
        ids=ids,
        phashes=phashes,
        is_deck=is_deck,
        variants=tuple(variants_list),
        postings={tok: tuple(ixs) for tok, ixs in raw_postings.items()},
    )
    if len(_LEX_INDEX_CACHE) >= 8:
        _LEX_INDEX_CACHE.pop(next(iter(_LEX_INDEX_CACHE)))
    _LEX_INDEX_CACHE[key] = built
    return built


def _match_geometrically(catalogue: Catalogue, image_bgr: np.ndarray, text: str, phash: int, *,
                         ocr: OcrEngine | None, data_dir: Path, only_deck: bool | None = None) -> MatchResult | None:
    """Match a shifted crop, uncropped window, or skewed view of a known slide via RootSIFT + USAC_MAGSAC rectification."""
    lex = _get_lex_index(catalogue)
    if lex is None:
        return None
    n_all = len(lex.ids)
    dists = np.bitwise_count(lex.phashes ^ np.uint64(phash))
    wa = Counter(words_of(_norm_math(text)))
    if n_all <= 16:
        cand_indices = range(n_all)
    else:
        cand_set = set(np.flatnonzero(dists <= 28).tolist())
        for tok in wa:
            cand_set.update(lex.postings.get(tok, ()))
        cand_indices = sorted(cand_set)

    shortlist: list[tuple[float, int, int]] = []
    wa_total = wa.total()
    for idx in cand_indices:
        if only_deck is not None and bool(lex.is_deck[idx]) != only_deck:
            continue
        dist = int(dists[idx])
        sid = int(lex.ids[idx])
        vc = lex.variants[idx]
        if vc[0].total() >= 3:
            best_rec = max(sum((wa & wb).values()) / max(1, wb.total()) for wb in vc)
            best_con = max(sum((wa & wb).values()) / wa_total for wb in vc) if wa_total > 0 else 0.0
            if (best_rec >= 0.45
                    or (wa_total >= 3 and best_con >= 0.70 and dist <= 22)
                    or dist <= 16
                    or (n_all <= 16 and best_rec >= 0.35)):
                score = max(best_rec, best_con * 0.85) - 0.01 * dist
                shortlist.append((-score, dist, sid))
        elif dist <= 28 or n_all <= 16:
            shortlist.append((0.01 * dist, dist, sid))
    if not shortlist:
        return None
    shortlist.sort()

    (fh, fw), frame_pts, frame_des = _rootsift_features(image_bgr)
    if frame_pts is None or frame_des is None:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    reader = ocr or configured().ocr
    frame_edges: np.ndarray | None = None

    best_hit: tuple[int, float, int, MatchResult] | None = None
    for _, _, slide_id in shortlist[:10]:
        slide = catalogue.get_slide(slide_id)
        pic_path = _safe_slide_picture(catalogue, slide_id, data_dir)
        if pic_path is None or not pic_path.exists():
            continue
        try:
            st = pic_path.stat()
        except OSError:
            continue
        (sh, sw), slide_pts, slide_des = _cached_slide_rootsift(str(pic_path), st.st_mtime_ns, st.st_size)
        if slide_pts is None or slide_des is None or sh < 32 or sw < 32:
            continue
        knn = matcher.knnMatch(slide_des, frame_des, k=2)
        good = [pair[0] for pair in knn if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
        if len(good) < MIN_HOMOGRAPHY_INLIERS:
            continue
        src_pts = slide_pts[[m.queryIdx for m in good]]
        dst_pts = frame_pts[[m.trainIdx for m in good]]
        H, inlier_mask = cv2.findHomography(src_pts, dst_pts, cv2.USAC_MAGSAC, 3.5)
        if H is None or inlier_mask is None:
            continue
        inliers = int(inlier_mask.sum())
        if inliers < MIN_HOMOGRAPHY_INLIERS or inliers < 0.35 * len(good):
            continue
        quad_ok = _valid_projected_quad(H, sw, sh, fw, fh)
        if quad_ok is None:
            continue
        Hn, oriented_area, vis_area = quad_ok
        if slide.page_number is None:
            if not (0.80 * fw * fh <= oriented_area <= 1.25 * fw * fh) or vis_area < 0.82 * fw * fh:
                continue
            if frame_edges is None:
                fg_map = np.max(image_bgr, axis=2) if image_bgr.ndim == 3 else image_bgr
                frame_edges = cv2.Canny(fg_map, 35, 105) > 0
            n_fe = int(frame_edges.sum())
            if n_fe >= 200:
                proj_mask = cv2.warpPerspective(np.ones((sh, sw), np.uint8), Hn, (fw, fh), flags=cv2.INTER_NEAREST)
                proj_safe = cv2.dilate(proj_mask, np.ones((5, 5), np.uint8)) > 0
                if int((frame_edges & ~proj_safe).sum()) >= max(120, int(0.06 * n_fe)):
                    continue
        try:
            H_inv = np.linalg.inv(Hn)
        except np.linalg.LinAlgError:
            continue
        warped = cv2.warpPerspective(image_bgr, H_inv, (sw, sh), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_REPLICATE)
        if slide.page_number is None and _recording_slides_visually_conflict(warped, pic_path):
            continue
        fov = cv2.warpPerspective(np.ones((fh, fw), np.uint8), H_inv, (sw, sh), flags=cv2.INTER_NEAREST) > 0
        warped_dist = hamming(phash_of(warped), slide.phash)
        diff_share = _bt_diff_share(warped, pic_path, bt_tolerant=True, color_sensitive=slide.page_number is None)
        b_texts = list(_slide_texts(slide))
        if any(same_words(_norm_math(text), bt) is True for bt in b_texts):
            cand_texts = [text]
        else:
            warped_ocr = reader.read(warped)
            cand_texts = [text, warped_ocr] if oriented_area >= 0.70 * fw * fh else [warped_ocr]
            if (slide.page_number is not None and diff_share < WARPED_MAX_DIFF
                    and all(numbers_conflict(_norm_math(ct), bt) for ct in cand_texts for bt in b_texts)):
                rendered_ocr = _read_rendered_picture(str(pic_path), st.st_mtime_ns, st.st_size, reader)
                if rendered_ocr:
                    b_texts.append(rendered_ocr)

        why: str | None = None
        tier = 0
        matched_text = cand_texts[0]
        hc_pixels: int | None = None
        for c_txt in cand_texts:
            a_norm = _norm_math(c_txt)
            wc = Counter(words_of(a_norm))
            for bt in b_texts:
                if numbers_conflict(a_norm, bt):
                    if not (slide.page_number is not None and inliers >= 100 and diff_share < WARPED_MAX_DIFF
                            and (words_in_common(a_norm, bt) or 0.0) >= 0.85):
                        continue
                    if hc_pixels is None:
                        hc_pixels = _high_contrast_diff_pixels(warped, pic_path, fov)
                    if hc_pixels > 80:
                        continue
                wb = Counter(words_of(bt))
                common = sum((wc & wb).values())
                recall = (common / wb.total()) if wb else 1.0
                contain = (common / wc.total()) if wc else 0.0
                verdict = same_words(a_norm, bt)
                if verdict is True and diff_share < 0.15:
                    why, tier = "words agree", 0
                elif verdict is None and warped_dist <= SURE_DISTANCE and diff_share < WARPED_MAX_DIFF:
                    why, tier = "few words, close fingerprint", 0
                elif (wb.total() == 0 or contain >= 0.65 or recall >= 0.45) and diff_share < NEARLY_IDENTICAL:
                    why, tier = "words wavered, pictures nearly identical", 0
                elif ((recall >= 0.65 or (wc.total() >= 3 and contain >= 0.80 and recall >= 0.30))
                      and diff_share < WARPED_MAX_DIFF):
                    why, tier = "geometric match", 0
                elif (slide.page_number is not None and inliers >= 60 and wc.total() >= 4
                      and contain >= 0.85 and recall >= 0.40
                      and (inliers >= 100 or diff_share <= 0.12)
                      and _subset_of_deck_page(warped, pic_path, fov)):
                    why, tier = "geometric match", 1
                if why is not None:
                    matched_text = c_txt
                    break
            if why is not None:
                break

        if why is None:
            continue
        origin = _origin(catalogue, slide)
        sim = words_in_common(_norm_math(matched_text), _norm_math(slide.text))
        res = MatchResult(slide_id, True, f"{origin}, {why}", warped_dist, sim)
        key = (tier, diff_share, warped_dist)
        if best_hit is None or key < best_hit[:3]:
            best_hit = (tier, diff_share, warped_dist, res)
            if tier == 0 and diff_share < 0.0005:
                break
    return best_hit[3] if best_hit is not None else None


def _fallback_candidates(catalogue: Catalogue, phash: int, text: str) -> list[tuple[int, int]]:
    """Wider visual and lexical slide candidates when Teams window chrome or live presenter ink shifts pHash/OCR."""
    seen: set[int] = set()
    candidates: list[tuple[int, int]] = []
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, GEOMETRY_DISTANCE):
        seen.add(slide_id)
        candidates.append((slide_id, distance))
    for slide_id in catalogue.find_slides_by_words(text, limit=12):
        if slide_id in seen:
            continue
        seen.add(slide_id)
        slide = catalogue.get_slide(slide_id)
        distance = int(np.bitwise_count(np.uint64(phash) ^ np.uint64(slide.phash)))
        candidates.append((slide_id, distance))
    return candidates


def _why_same_framed_or_inked(
    catalogue: Catalogue, image_bgr: np.ndarray, text: str, slide: SlideRecord, distance: int
) -> str | None:
    """Verify whether `image_bgr` shows `slide` inside window chrome or under live presenter annotations."""
    if numbers_conflict(text, slide.text):
        return None
    if same_words(text, slide.text) is True:
        if distance <= GEOMETRY_DISTANCE:
            return "words agree"
        if _same_geometry(image_bgr, _slide_picture(catalogue, slide)):
            return "words and layout agree"
    if _lexical_corroboration(text, slide.text) and _same_geometry(image_bgr, _slide_picture(catalogue, slide)):
        return "layout agrees despite framing or annotations"
    return None


def _lexical_corroboration(frame_text: str, slide_text: str) -> bool:
    """Require meaningful shared wording so two unrelated slides on one visual template never merge."""
    common = words_in_common(frame_text, slide_text)
    if common is not None and common >= 0.45:
        return True
    slide_words = words_of(slide_text)
    if len(slide_words) < MIN_WORDS:
        return False
    shared = sum((Counter(words_of(frame_text)) & Counter(slide_words)).values())
    return (shared / len(slide_words)) >= 0.60


def _slide_picture(catalogue: Catalogue, slide: SlideRecord) -> np.ndarray | None:
    """Load the stored BGR image of a slide, or render its PDF page on demand."""
    if slide.image_path is not None and slide.image_path.exists():
        return cv2.imread(str(slide.image_path))
    if slide.page_number is not None:
        source = catalogue.source(slide.origin_source_id)
        if source.kind == "pdf" and source.path.exists():
            try:
                with pymupdf.open(source.path) as doc:
                    if 1 <= slide.page_number <= doc.page_count:
                        return render_page(doc[slide.page_number - 1], 960)
            except Exception:
                return None
    return None


def _resize_max_width(image_bgr: np.ndarray, max_width: int = 960) -> np.ndarray:
    h, w = image_bgr.shape[:2]
    if w <= max_width:
        return image_bgr
    scale = max_width / w
    return cv2.resize(image_bgr, (max_width, max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def _same_geometry(image_bgr: np.ndarray, stored_bgr: np.ndarray | None) -> bool:
    """Planar ORB + Lowe-ratio + RANSAC homography check tolerant to window framing and partial pen ink."""
    if stored_bgr is None:
        return False
    g1 = cv2.cvtColor(_resize_max_width(image_bgr), cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(_resize_max_width(stored_bgr), cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(nfeatures=600)
    kp1, des1 = orb.detectAndCompute(g1, None)
    kp2, des2 = orb.detectAndCompute(g2, None)
    if des1 is None or des2 is None or len(kp1) < MIN_ORB_INLIERS or len(kp2) < MIN_ORB_INLIERS:
        return False
    raw_matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(des1, des2, k=2)
    good = [pair[0] for pair in raw_matches if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(good) < MIN_ORB_INLIERS:
        return False
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    homography, mask = cv2.findHomography(pts1, pts2, cv2.RANSAC, 5.0)
    if homography is None or mask is None:
        return False
    inliers = mask.ravel().astype(bool)
    n_inliers = int(inliers.sum())
    if n_inliers < MIN_ORB_INLIERS or (n_inliers / len(good)) < MIN_ORB_INLIER_RATIO:
        return False
    pts_in = pts2[inliers, 0, :]
    span_w = float(pts_in[:, 0].max() - pts_in[:, 0].min())
    span_h = float(pts_in[:, 1].max() - pts_in[:, 1].min())
    h2, w2 = g2.shape[:2]
    return (span_w * span_h) >= MIN_INLIER_AREA_SHARE * (w2 * h2)


