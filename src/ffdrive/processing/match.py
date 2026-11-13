"""Step 3, pass 3: join build steps, then look for the same slide in the catalogue."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import SlideRecord
from ffdrive.core.words import numbers_conflict, same_words, words_in_common, words_of
from ffdrive.engines import configured
from ffdrive.engines.ocr.interface import OcrEngine
from ffdrive.processing.fingerprint import hamming, phash_of
from ffdrive.processing.pictures import save_picture

SEARCH_DISTANCE = 12  # fingerprints within this many bits are checked further
SURE_DISTANCE = 6  # when the words cannot tell, fingerprints this close are the same slide
PIXEL_DELTA = 40  # grey levels: a pixel has changed when it differs by more than this
NEARLY_IDENTICAL = 0.01  # two pictures of one slide differ in fewer than this share of pixels: the mouse pointer
WARPED_MAX_DIFF = 0.03  # after homography rectification, resampling/codec noise stays below this BT-diff share
MIN_HOMOGRAPHY_INLIERS = 18  # RootSIFT + USAC_MAGSAC inliers required for a windowed or skewed slide match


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
    for slide_id, distance in catalogue.find_slides_by_fingerprint(phash, SEARCH_DISTANCE):  # closest first
        slide = catalogue.get_slide(slide_id)
        similarity = words_in_common(text_norm, _norm_math(slide.text))
        nearest = nearest or (distance, similarity)
        why = _why_same(image_bgr, text, slide, distance,
                        stored_getter=lambda sid=slide_id: _safe_slide_picture(catalogue, sid, eff_data_dir))
        if why is None:
            continue
        if slide.page_number is None and (slide.image_path is None or not slide.image_path.exists()):
            # an earlier run stopped before this slide's picture was written: write it now
            catalogue.set_slide_image(slide_id, save_picture(image_bgr, slides_dir, slide_id))
        origin = _origin(catalogue, slide)
        return MatchResult(slide_id, True, f"{origin}, {why}", distance, similarity)
    geo = _match_geometrically(catalogue, image_bgr, text, phash, ocr=ocr, data_dir=eff_data_dir)
    if geo is not None:
        return geo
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


def _why_same(image_bgr: np.ndarray, text: str, slide: SlideRecord, distance: int, *,
              stored_getter=None) -> str | None:
    """What shows the picture is this slide, or None when it is not."""
    a_norm, b_norm = _norm_math(text), _norm_math(slide.text)
    verdict = same_words(a_norm, b_norm)
    if verdict:
        return "words agree"
    if verdict is None:  # too few words to tell
        return "few words, close fingerprint" if distance <= SURE_DISTANCE else None
    if not numbers_conflict(a_norm, b_norm):
        if slide.image_path is not None and slide.image_path.exists():
            if _nearly_identical(image_bgr, slide.image_path):
                return "words wavered, pictures nearly identical"  # the reading wavered; the pictures decide
        elif stored_getter is not None and max(len(words_of(a_norm)), len(words_of(b_norm))) >= 3:
            if _nearly_identical(image_bgr, stored_getter(), bt_tolerant=True):
                return "words wavered, pictures nearly identical"
    return None


def _nearly_identical(image_bgr: np.ndarray, stored: Path | None, *,
                      max_diff_share: float = NEARLY_IDENTICAL, bt_tolerant: bool = False) -> bool:
    """Whether a picture is the stored picture of a slide up to a few pixels such as the mouse pointer; `bt_tolerant`
    adds 3x3 Birchfield-Tomasi subpixel tolerance when comparing against a separately rendered PDF page or warp."""
    if stored is None or not stored.exists() or image_bgr.size == 0:
        return False
    other = cv2.imread(str(stored), cv2.IMREAD_COLOR)
    if other is None or other.size == 0:
        return False
    resized = other.shape != image_bgr.shape
    if resized:
        other = cv2.resize(other, (image_bgr.shape[1], image_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY)
    if not bt_tolerant and not resized:
        return float((np.abs(a.astype(np.int16) - b.astype(np.int16)) > PIXEL_DELTA).mean()) < max_diff_share
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a.astype(np.int16), b.astype(np.int16)
    d_ab = np.maximum(0, np.maximum(ai - cv2.dilate(b, k3).astype(np.int16), cv2.erode(b, k3).astype(np.int16) - ai))
    d_ba = np.maximum(0, np.maximum(bi - cv2.dilate(a, k3).astype(np.int16), cv2.erode(a, k3).astype(np.int16) - bi))
    return float((np.maximum(d_ab, d_ba) > PIXEL_DELTA).mean()) < max_diff_share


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


def _valid_projected_quad(H: np.ndarray, sw: int, sh: int, fw: int, fh: int) -> np.ndarray | None:
    """Return the projected 4x2 quad when `H` is orientation-preserving, non-wrapping, sane in aspect, and inside the frame."""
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
    return Hn


def _match_geometrically(catalogue: Catalogue, image_bgr: np.ndarray, text: str, phash: int, *,
                         ocr: OcrEngine | None, data_dir: Path) -> MatchResult | None:
    """Match an uncropped window or skewed camera view of a known slide via RootSIFT + USAC_MAGSAC rectification."""
    all_candidates = catalogue.find_slides_by_fingerprint(phash, 64)
    if not all_candidates:
        return None
    wa = Counter(words_of(_norm_math(text)))
    shortlist: list[tuple[float, int, int]] = []
    for sid, dist in all_candidates:
        slide = catalogue.get_slide(sid)
        wb = Counter(words_of(_norm_math(slide.text)))
        if wb.total() >= 3:
            recall = sum((wa & wb).values()) / wb.total()
            if recall >= 0.50 or (len(all_candidates) <= 16 and recall >= 0.35):
                shortlist.append((-recall, dist, sid))
        elif dist <= 28 or len(all_candidates) <= 16:
            shortlist.append((0.0, dist, sid))
    if not shortlist:
        return None
    shortlist.sort()

    (fh, fw), frame_pts, frame_des = _rootsift_features(image_bgr)
    if frame_pts is None or frame_des is None:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    reader = ocr or configured().ocr

    for _, _, slide_id in shortlist[:8]:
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
        Hn = _valid_projected_quad(H, sw, sh, fw, fh)
        if Hn is None:
            continue
        try:
            H_inv = np.linalg.inv(Hn)
        except np.linalg.LinAlgError:
            continue
        warped = cv2.warpPerspective(image_bgr, H_inv, (sw, sh), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_REPLICATE)
        warped_dist = hamming(phash_of(warped), slide.phash)
        warped_text = text if same_words(_norm_math(text), _norm_math(slide.text)) is True else reader.read(warped)
        why = _why_same(warped, warped_text, slide, warped_dist, stored_getter=lambda p=pic_path: p)
        if why is None and not numbers_conflict(_norm_math(warped_text), _norm_math(slide.text)):
            wb = Counter(words_of(_norm_math(slide.text)))
            ww = Counter(words_of(_norm_math(warped_text)))
            recall = (sum((ww & wb).values()) / wb.total()) if wb else 1.0
            if recall >= 0.65 and _nearly_identical(warped, pic_path, max_diff_share=WARPED_MAX_DIFF, bt_tolerant=True):
                why = "geometric match"
        if why is None:
            continue
        origin = _origin(catalogue, slide)
        sim = words_in_common(_norm_math(warped_text), _norm_math(slide.text))
        return MatchResult(slide_id, True, f"{origin}, {why}", warped_dist, sim)
    return None
