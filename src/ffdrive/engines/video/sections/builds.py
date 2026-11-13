"""Join brief occlusions, adjacent identical stretches, progressive bullet builds, and live-ink additions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence

import cv2
import numpy as np

from ffdrive.core.models import Sentence
from ffdrive.core.words import numbers_conflict, same_words, words_in_common, words_of
from ffdrive.engines.video.sections.area import compute_ssim, hamming_dist, monotonic_edge_inclusion
from ffdrive.engines.video.sections.attention import (
    compute_nonlocal_build_targets,
    compute_speech_screen_cross_attention,
    cross_attention_blocks_merge,
)
from ffdrive.engines.video.sections.detectors import dedup_ocr_lines
from ffdrive.engines.video.sections.stretches import SpanCandidate


def _still_shown_thumb(earlier: np.ndarray, later: np.ndarray) -> bool:
    if earlier.shape != later.shape:
        later = cv2.resize(later, (earlier.shape[1], earlier.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(earlier, cv2.COLOR_BGR2GRAY).astype(np.int16)
    b = cv2.cvtColor(later, cv2.COLOR_BGR2GRAY).astype(np.int16)
    drawn = np.abs(a - int(np.median(a))) > 40
    if not drawn.any():
        return True
    kept = drawn & (np.abs(a - b) <= 40)
    return bool(kept.sum() >= 0.90 * drawn.sum())


def _first_line(text: str) -> str:
    for ln in text.splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _is_purely_additive_visual_build(earlier: np.ndarray, later: np.ndarray,
                                     valid_mask: np.ndarray | None = None) -> bool:
    """Whether >= 98% of `earlier`'s foreground strokes persist in `later` while substantial new content is added."""
    if earlier.shape != later.shape:
        later = cv2.resize(later, (earlier.shape[1], earlier.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(earlier, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(later, cv2.COLOR_BGR2GRAY)
    bg = int(np.median(a))
    drawn_a = np.abs(a.astype(np.int16) - bg) > 36
    drawn_b = np.abs(b.astype(np.int16) - bg) > 36
    if valid_mask is not None:
        m = (valid_mask if valid_mask.shape == a.shape
             else cv2.resize(valid_mask.astype(np.uint8), (a.shape[1], a.shape[0]), interpolation=cv2.INTER_NEAREST) > 0)
        drawn_a &= m
        drawn_b &= m
    n_a = int(drawn_a.sum())
    if n_a < 200:
        return False
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = a.astype(np.int16), b.astype(np.int16)
    bt_ab = np.maximum(0, np.maximum(ai - cv2.dilate(b, k3).astype(np.int16), cv2.erode(b, k3).astype(np.int16) - ai))
    erased = int((drawn_a & (bt_ab > 32)).sum())
    a_dil = cv2.dilate(drawn_a.astype(np.uint8), k3) > 0
    added = int((drawn_b & (~a_dil) & (np.abs(bi - ai) > 36)).sum())
    return erased <= 0.02 * n_a and added >= max(250, int(0.12 * n_a)) and added >= 10 * max(1, erased)


def _intersect_static_masks(mask_a: np.ndarray | None, mask_b: np.ndarray | None,
                            target_hw: tuple[int, int]) -> np.ndarray | None:
    """Intersection of two optional static masks resized to `target_hw = (h, w)`."""
    if mask_a is None and mask_b is None:
        return None
    th, tw = target_hw

    def _fit(m: np.ndarray) -> np.ndarray:
        if m.shape == (th, tw):
            return m
        return cv2.resize(m.astype(np.uint8), (tw, th), interpolation=cv2.INTER_NEAREST) > 0

    if mask_a is None:
        return _fit(mask_b)  # type: ignore[arg-type]
    if mask_b is None:
        return _fit(mask_a)
    return _fit(mask_a) & _fit(mask_b)


def _is_pointer_only_diff(a_bgr: np.ndarray, b_bgr: np.ndarray, valid_mask: np.ndarray | None) -> bool:
    """Whether two slide thumbnails differ only in a tiny mouse-pointer / cursor footprint (`<= 0.4%` of pixels)."""
    if a_bgr is None or b_bgr is None or a_bgr.size == 0 or b_bgr.size == 0:
        return False
    if a_bgr.shape != b_bgr.shape:
        b_bgr = cv2.resize(b_bgr, (a_bgr.shape[1], a_bgr.shape[0]), interpolation=cv2.INTER_AREA)
    d = cv2.absdiff(a_bgr, b_bgr)
    mx = d if d.ndim == 2 else np.max(d, axis=2)
    chg = mx > 32
    if valid_mask is not None:
        m = (valid_mask if valid_mask.shape == chg.shape
             else cv2.resize(valid_mask.astype(np.uint8), (chg.shape[1], chg.shape[0]), interpolation=cv2.INTER_NEAREST) > 0)
        denom = max(1, int(m.sum()))
        return (int((chg & m).sum()) / denom) <= 0.004
    return float(chg.mean()) <= 0.004


def _has_no_local_stroke_change(a_bgr: np.ndarray, b_bgr: np.ndarray, valid_mask: np.ndarray | None) -> bool:
    """Whether no 16x16 patch on a 320x180 grid has crisp added/erased strokes inside `valid_mask`."""
    if a_bgr is None or b_bgr is None or a_bgr.size == 0 or b_bgr.size == 0:
        return False
    ga = cv2.resize(cv2.cvtColor(a_bgr, cv2.COLOR_BGR2GRAY) if a_bgr.ndim == 3 else a_bgr,
                    (320, 180), interpolation=cv2.INTER_AREA)
    gb = cv2.resize(cv2.cvtColor(b_bgr, cv2.COLOR_BGR2GRAY) if b_bgr.ndim == 3 else b_bgr,
                    (320, 180), interpolation=cv2.INTER_AREA)
    k3 = np.ones((3, 3), np.uint8)
    ai, bi = ga.astype(np.int16), gb.astype(np.int16)
    bt_ab = np.maximum(0, np.maximum(ai - cv2.dilate(gb, k3).astype(np.int16), cv2.erode(gb, k3).astype(np.int16) - ai))
    bt_ba = np.maximum(0, np.maximum(bi - cv2.dilate(ga, k3).astype(np.int16), cv2.erode(ga, k3).astype(np.int16) - bi))
    chg = np.maximum(bt_ab, bt_ba) > 36
    if valid_mask is not None:
        m = cv2.resize(valid_mask.astype(np.uint8), (320, 180), interpolation=cv2.INTER_NEAREST)
        m_safe = cv2.erode(m, k3) > 0
        chg &= m_safe
    blocks = chg[:176, :320].reshape(11, 16, 20, 16).sum(axis=(1, 3))
    return int(blocks.max()) <= 6


def _bt_3ch_share(a_bgr: np.ndarray, b_bgr: np.ndarray, valid_mask: np.ndarray | None = None, delta: int = 28) -> float:
    """Share of 320x180 pixels whose 3-channel Birchfield-Tomasi dissimilarity exceeds `delta`."""
    if a_bgr is None or b_bgr is None or a_bgr.size == 0 or b_bgr.size == 0:
        return 1.0
    a = cv2.resize(a_bgr, (320, 180), interpolation=cv2.INTER_AREA)
    b = cv2.resize(b_bgr, (320, 180), interpolation=cv2.INTER_AREA)
    k3 = np.ones((3, 3), np.uint8)
    dab = cv2.max(cv2.subtract(a, cv2.dilate(b, k3)), cv2.subtract(cv2.erode(b, k3), a))
    dba = cv2.max(cv2.subtract(b, cv2.dilate(a, k3)), cv2.subtract(cv2.erode(a, k3), b))
    both = cv2.max(dab, dba)
    mx = both if both.ndim == 2 else np.max(both, axis=2)
    chg = mx > delta
    if valid_mask is not None:
        m = cv2.erode(cv2.resize(valid_mask.astype(np.uint8), (320, 180), interpolation=cv2.INTER_NEAREST), k3) > 0
        return int((chg & m).sum()) / max(1, int(m.sum()))
    return float(chg.mean())


def _has_spotlight_region_shift(
    a_bgr: np.ndarray | None, b_bgr: np.ndarray | None, valid_mask: np.ndarray | None = None
) -> bool:
    """Whether a highlighted card/callout shifted from one spatial region in `a_bgr` to another in `b_bgr`."""
    if a_bgr is None or b_bgr is None or a_bgr.size == 0 or b_bgr.size == 0:
        return False
    a = cv2.resize(a_bgr, (320, 180), interpolation=cv2.INTER_AREA)
    b = cv2.resize(b_bgr, (320, 180), interpolation=cv2.INTER_AREA)
    va = a if a.ndim == 2 else np.max(a, axis=2)
    vb = b if b.ndim == 2 else np.max(b, axis=2)
    k3 = np.ones((3, 3), np.uint8)
    gain_a = cv2.subtract(va, cv2.dilate(vb, k3)) > 26
    gain_b = cv2.subtract(vb, cv2.dilate(va, k3)) > 26
    denom = 320 * 180
    if valid_mask is not None:
        m = cv2.erode(cv2.resize(valid_mask.astype(np.uint8), (320, 180), interpolation=cv2.INTER_NEAREST), k3) > 0
        gain_a &= m
        gain_b &= m
        denom = max(1, int(m.sum()))
    if int(gain_a.sum()) / denom >= 0.012 and int(gain_b.sum()) / denom >= 0.012:
        ya, xa = np.nonzero(gain_a)
        yb, xb = np.nonzero(gain_b)
        shift = float(np.hypot(xa.mean() / 320.0 - xb.mean() / 320.0, ya.mean() / 180.0 - yb.mean() / 180.0))
        return shift >= 0.11
    return False


def _span_image(sp: SpanCandidate) -> np.ndarray | None:
    if sp.frame_path is not None and sp.frame_path.exists():
        img = cv2.imread(str(sp.frame_path), cv2.IMREAD_COLOR)
        if img is not None and img.size > 0:
            return img
    return sp.thumb_bgr


def _sift_keypoints(image_bgr: np.ndarray) -> tuple[np.ndarray | None, np.ndarray | None]:
    if image_bgr.ndim == 2:
        gray = image_bgr
    else:
        luma = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        gray = np.max(image_bgr, axis=2) if float(np.median(luma)) < 85.0 else luma
    sift = cv2.SIFT_create(nfeatures=800, contrastThreshold=0.02)
    kps, des = sift.detectAndCompute(gray, None)
    if des is None or len(kps) < 12:
        return None, None
    pts = np.array([kp.pt for kp in kps], dtype=np.float32)
    l1 = des / (np.linalg.norm(des, ord=1, axis=1, keepdims=True) + 1e-7)
    return pts, np.sqrt(l1).astype(np.float32)


def _is_zoom_out_superset(earlier: SpanCandidate, later: SpanCandidate) -> bool:
    """Whether `earlier` is a zoomed-in or mid-pan sub-crop of the completed overview `later`."""
    ea = _span_image(earlier)
    la = _span_image(later)
    if ea is None or la is None or ea.size == 0 or la.size == 0:
        return False
    eh, ew = ea.shape[:2]
    lh, lw = la.shape[:2]
    if min(eh, ew, lh, lw) < 48:
        return False
    e_pts, e_des = _sift_keypoints(ea)
    l_pts, l_des = _sift_keypoints(la)
    if e_pts is None or e_des is None or l_pts is None or l_des is None:
        return False
    knn = cv2.BFMatcher(cv2.NORM_L2).knnMatch(e_des, l_des, k=2)
    good = [pair[0] for pair in knn if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(good) < 12:
        return False
    H, mask = cv2.findHomography(
        e_pts[[m.queryIdx for m in good]], l_pts[[m.trainIdx for m in good]], cv2.USAC_MAGSAC, 3.5
    )
    if H is None or mask is None or int(mask.sum()) < 12 or int(mask.sum()) < 0.35 * len(good):
        return False
    if abs(float(H[2, 2])) < 1e-6:
        return False
    Hn = H / float(H[2, 2])
    corners = np.array([[0.0, 0.0], [float(ew), 0.0], [float(ew), float(eh)], [0.0, float(eh)]], dtype=np.float32)
    proj = cv2.perspectiveTransform(corners.reshape(4, 1, 2), Hn).reshape(4, 2)
    if not np.all(np.isfinite(proj)):
        return False
    area = float(cv2.contourArea(proj, oriented=True))
    if area <= 0.0 or not cv2.isContourConvex(np.round(proj).astype(np.int32)):
        return False
    if not (0.14 * lw * lh <= area <= 0.88 * lw * lh):
        return False
    vis_area, _ = cv2.intersectConvexConvex(proj, np.array([[0, 0], [lw, 0], [lw, lh], [0, lh]], dtype=np.float32))
    if float(vis_area) < 0.70 * area:
        return False

    try:
        H_inv = np.linalg.inv(Hn)
    except np.linalg.LinAlgError:
        return False
    warped_la = cv2.warpPerspective(la, H_inv, (ew, eh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    fov = cv2.warpPerspective(np.ones((lh, lw), np.uint8), H_inv, (ew, eh), flags=cv2.INTER_NEAREST)
    fov_safe = cv2.erode(fov, np.ones((5, 5), np.uint8)) > 0
    if int(fov_safe.sum()) < int(0.45 * ew * eh):
        return False
    if _bt_3ch_share(ea, warped_la, valid_mask=fov_safe, delta=32) > 0.038:
        return False

    va = np.max(ea, axis=2) if ea.ndim == 3 else ea
    vb = np.max(warped_la, axis=2) if warped_la.ndim == 3 else warped_la
    bg = int(np.median(va[fov_safe]))
    drawn_e = (np.abs(va.astype(np.int16) - bg) > 30) & fov_safe
    if int(drawn_e.sum()) < 120:
        return False
    k3 = np.ones((3, 3), np.uint8)
    vi, wi = va.astype(np.int16), vb.astype(np.int16)
    bt_ew = np.maximum(0, np.maximum(vi - cv2.dilate(vb, k3).astype(np.int16), cv2.erode(vb, k3).astype(np.int16) - vi))
    if int((drawn_e & (bt_ew <= 32)).sum()) < 0.92 * int(drawn_e.sum()):
        return False

    later_fg = np.max(la, axis=2) if la.ndim == 3 else la
    later_edges = cv2.Canny(later_fg, 35, 105) > 0
    n_le = int(later_edges.sum())
    if n_le < 150:
        return False
    proj_mask = cv2.warpPerspective(np.ones((eh, ew), np.uint8), Hn, (lw, lh), flags=cv2.INTER_NEAREST)
    proj_safe = cv2.dilate(proj_mask, np.ones((5, 5), np.uint8)) > 0
    return int((later_edges & ~proj_safe).sum()) >= max(100, int(0.08 * n_le))


def _can_merge_same_slide(
    a: SpanCandidate,
    b: SpanCandidate,
    ssim: float,
    pointer_only: bool = False,
    no_stroke_diff: bool = False,
) -> bool:
    """Whether two visually close spans also agree in their words (preventing distinct minimalist titles from merging)."""
    if numbers_conflict(a.text, b.text):
        return False
    verdict = same_words(a.text, b.text)
    if verdict is True or verdict is None:
        return True
    wic = words_in_common(a.text, b.text)
    if wic is None:
        return True
    if pointer_only and ssim >= 0.990 and wic >= 0.50:
        return True
    if no_stroke_diff and ssim >= 0.960 and wic >= 0.72:
        return True
    return wic >= 0.80 and ssim >= 0.992


def consolidate_spans(
    spans: list[SpanCandidate],
    on_join: Callable[[SpanCandidate, SpanCandidate], None] | None = None,
    *,
    occlusion_bridge_s: float = 6.0,
    merge_builds: bool = True,
    speech: Sequence[Sentence] = (),
    use_attention: bool = True,
) -> list[SpanCandidate]:
    """Bridge brief occlusions, merge adjacent identical slides, and optionally join progressive builds."""
    # Step 1: Bridge brief interruptions/occlusions (<= occlusion_bridge_s, non-demo, non-speaker)
    if occlusion_bridge_s <= 0.0:
        bridged = list(spans)
    else:
        max_mid_dur = min(5.0, occlusion_bridge_s)
        bridged = []
        i = 0
        while i < len(spans):
            cur = spans[i]
            while cur.kind in ("slide", "slide_with_motion") and cur.thumb_bgr is not None:
                merged_step = False
                for j in range(i + 2, min(len(spans), i + 5)):
                    later = spans[j]
                    if later.kind not in ("slide", "slide_with_motion") or later.thumb_bgr is None:
                        continue
                    if later.start_s - cur.end_s > occlusion_bridge_s:
                        break
                    mid_spans = spans[i + 1 : j]
                    if any(
                        (m.end_s - m.start_s) > max_mid_dur or m.kind in ("motion_demo", "camera_people")
                        for m in mid_spans
                    ):
                        continue
                    joint_mask = _intersect_static_masks(cur.static_mask, later.static_mask, cur.thumb_bgr.shape[:2])
                    if _has_spotlight_region_shift(cur.thumb_bgr, later.thumb_bgr, joint_mask):
                        continue
                    ssim_bridge = compute_ssim(cur.thumb_bgr, later.thumb_bgr, valid_mask=joint_mask)
                    ptr_bridge = (hamming_dist(cur.phash, later.phash) <= 4
                                  and ssim_bridge >= 0.990
                                  and _is_pointer_only_diff(cur.thumb_bgr, later.thumb_bgr, joint_mask))
                    no_stroke = ("slide_with_motion" in (cur.kind, later.kind)
                                 and ssim_bridge >= 0.960
                                 and _has_no_local_stroke_change(cur.thumb_bgr, later.thumb_bgr, joint_mask))
                    if ((hamming_dist(cur.phash, later.phash) <= 6 or (joint_mask is not None and ssim_bridge >= 0.95))
                            and ssim_bridge >= 0.92
                            and _can_merge_same_slide(
                                cur, later, ssim_bridge, pointer_only=ptr_bridge, no_stroke_diff=no_stroke
                            )):
                        chosen = later if later.sharpness >= 0.95 * cur.sharpness else cur
                        cur = SpanCandidate(
                            kind="slide_with_motion" if "slide_with_motion" in (cur.kind, later.kind) else "slide",
                            start_s=cur.start_s, end_s=later.end_s, crop_box=chosen.crop_box,
                            frame_path=chosen.frame_path, thumb_bgr=chosen.thumb_bgr, phash=chosen.phash,
                            sharpness=chosen.sharpness, static_mask=chosen.static_mask,
                            text=later.text if len(later.text) >= len(cur.text) else cur.text,
                        )
                        i = j
                        merged_step = True
                        break
                if not merged_step:
                    break
            bridged.append(cur)
            i += 1

    # Step 2: Merge adjacent identical slides (such as pointer motion, brief cursor waves, or layout boundaries)
    deduped: list[SpanCandidate] = []
    for sp in bridged:
        if (deduped
                and deduped[-1].kind in ("slide", "slide_with_motion")
                and sp.kind in ("slide", "slide_with_motion")
                and (sp.start_s - deduped[-1].end_s) <= 12.0
                and deduped[-1].thumb_bgr is not None
                and sp.thumb_bgr is not None):
            prev = deduped[-1]
            assert prev.thumb_bgr is not None
            gap_s = sp.start_s - prev.end_s
            adj_mask = _intersect_static_masks(prev.static_mask, sp.static_mask, prev.thumb_bgr.shape[:2])
            adj_ssim = compute_ssim(prev.thumb_bgr, sp.thumb_bgr, valid_mask=adj_mask)
            ptr_only = (hamming_dist(prev.phash, sp.phash) <= 4
                        and adj_ssim >= 0.990
                        and _is_pointer_only_diff(prev.thumb_bgr, sp.thumb_bgr, adj_mask))
            motion_hold = ("slide_with_motion" in (prev.kind, sp.kind)
                           and gap_s <= 6.0
                           and adj_ssim >= 0.960
                           and _has_no_local_stroke_change(prev.thumb_bgr, sp.thumb_bgr, adj_mask))
            if ((abs(gap_s) <= 0.8 or ptr_only or motion_hold)
                    and not _has_spotlight_region_shift(prev.thumb_bgr, sp.thumb_bgr, adj_mask)
                    and (hamming_dist(prev.phash, sp.phash) <= 6 or (adj_mask is not None and adj_ssim >= 0.95))
                    and adj_ssim >= 0.92
                    and _can_merge_same_slide(prev, sp, adj_ssim, pointer_only=ptr_only, no_stroke_diff=motion_hold)):
                merged_txt = (dedup_ocr_lines([prev.text, sp.text])
                              if (ptr_only or motion_hold) and prev.text and sp.text
                              else (sp.text if len(sp.text) >= len(prev.text) else prev.text))
                if sp.sharpness > prev.sharpness * 1.05 and sp.frame_path is not None:
                    prev.crop_box = sp.crop_box
                    prev.frame_path = sp.frame_path
                    prev.thumb_bgr = sp.thumb_bgr
                    prev.phash = sp.phash
                    prev.sharpness = sp.sharpness
                    prev.static_mask = sp.static_mask if sp.static_mask is not None else adj_mask
                elif prev.static_mask is None and sp.static_mask is not None:
                    prev.static_mask = adj_mask
                prev.text = merged_txt
                prev.end_s = sp.end_s
                if sp.kind == "slide_with_motion":
                    prev.kind = "slide_with_motion"
                continue
        deduped.append(sp)

    if not merge_builds:
        return deduped

    cross_profile = (
        compute_speech_screen_cross_attention(
            speech,
            [(s.start_s, s.end_s) for s in deduped],
            [s.text for s in deduped],
        )
        if (use_attention and speech and len(deduped) >= 2)
        else None
    )

    # Step 3: Join progressive bullet builds and live-ink whiteboard strokes into the completed slide
    prog: list[SpanCandidate] = []
    prog_src_idx: list[int] = []
    for cur_idx, sp in enumerate(deduped):
        max_build_gap = 8.0 if (prog and "slide_with_motion" in (prog[-1].kind, sp.kind)) else 4.0
        if (prog
                and prog[-1].kind in ("slide", "slide_with_motion")
                and sp.kind in ("slide", "slide_with_motion")
                and (sp.start_s - prog[-1].end_s) <= max_build_gap
                and prog[-1].thumb_bgr is not None
                and sp.thumb_bgr is not None):
            prev = prog[-1]
            assert prev.thumb_bgr is not None
            build_mask = _intersect_static_masks(prev.static_mask, sp.static_mask, prev.thumb_bgr.shape[:2])
            num_conflict = numbers_conflict(prev.text, sp.text)
            if (
                not num_conflict
                and (prev.end_s - prev.start_s) <= 9.5
                and (sp.start_s - prev.end_s) <= 1.5
                and (sp.end_s - sp.start_s) >= max(4.0, prev.end_s - prev.start_s)
                and _is_zoom_out_superset(prev, sp)
            ):
                if on_join is not None:
                    on_join(prev, sp)
                sp.start_s = prev.start_s
                if prev.kind == "slide_with_motion":
                    sp.kind = "slide_with_motion"
                prog[-1] = sp
                prog_src_idx[-1] = cur_idx
                continue

            if _has_spotlight_region_shift(prev.thumb_bgr, sp.thumb_bgr, build_mask):
                prog.append(sp)
                prog_src_idx.append(cur_idx)
                continue

            we, wl = Counter(words_of(prev.text)), Counter(words_of(sp.text))
            wic_val = words_in_common(prev.text, sp.text)
            words_compatible = (
                same_words(prev.text, sp.text) is not False
                or (wic_val is not None and wic_val >= 0.75)
                or (max(we.total(), wl.total()) >= 6 and (wic_val or 0.0) >= 0.25)
            )
            micro_highlight = (
                not num_conflict
                and (sp.start_s - prev.end_s) <= 2.5
                and words_compatible
                and compute_ssim(prev.thumb_bgr, sp.thumb_bgr, valid_mask=build_mask) >= 0.968
                and _bt_3ch_share(prev.thumb_bgr, sp.thumb_bgr, build_mask, delta=28) <= 0.034
            )
            prev_in_spotlight_seq = (
                len(prog) >= 2
                and prog[-2].kind in ("slide", "slide_with_motion")
                and prog[-2].thumb_bgr is not None
                and _has_spotlight_region_shift(prog[-2].thumb_bgr, prev.thumb_bgr, build_mask)
            )
            if prev_in_spotlight_seq and not micro_highlight:
                prog.append(sp)
                prog_src_idx.append(cur_idx)
                continue

            additive_visual = False
            if num_conflict:
                fl_a, fl_b = _first_line(prev.text), _first_line(sp.text)
                if (numbers_conflict(fl_a, fl_b)
                        or (words_in_common(fl_a, fl_b) or 0.0) < 0.80
                        or not _is_purely_additive_visual_build(prev.thumb_bgr, sp.thumb_bgr, build_mask)):
                    prog.append(sp)
                    prog_src_idx.append(cur_idx)
                    continue
                additive_visual = True

            ok_edge, containment = monotonic_edge_inclusion(prev.thumb_bgr, sp.thumb_bgr, valid_mask=build_mask)
            word_contain = (sum((we & wl).values()) / we.total()) if we else 1.0
            if (
                not additive_visual
                and not num_conflict
                and ok_edge
                and containment >= 0.94
                and (0.55 <= word_contain < 0.75 or max(we.total(), wl.total()) <= 5)
            ):
                additive_visual = _is_purely_additive_visual_build(prev.thumb_bgr, sp.thumb_bgr, build_mask)
            lexical_build = (not num_conflict and abs(sp.start_s - prev.end_s) <= 0.6 and bool(we)
                             and we.total() < wl.total() and not (we - wl)
                             and _still_shown_thumb(prev.thumb_bgr, sp.thumb_bgr))
            edge_build = ok_edge and (
                (not num_conflict and (we.total() < 3 or word_contain >= 0.75)
                 and (containment >= 0.92 or (wl.total() >= we.total() and word_contain >= 0.80)))
                or (
                    additive_visual
                    and containment >= 0.91
                    and (word_contain >= 0.60 or (not num_conflict and max(we.total(), wl.total()) <= 5))
                )
            )
            if (
                edge_build
                and not lexical_build
                and not additive_visual
                and not micro_highlight
                and cross_attention_blocks_merge(prev, sp, prog_src_idx[-1], cur_idx, cross_profile, speech)
            ):
                prog.append(sp)
                prog_src_idx.append(cur_idx)
                continue

            if lexical_build or edge_build or micro_highlight:
                if on_join is not None:
                    on_join(prev, sp)
                if micro_highlight and prev.text and sp.text:
                    sp.text = dedup_ocr_lines([prev.text, sp.text])
                sp.start_s = prev.start_s
                if prev.kind == "slide_with_motion":
                    sp.kind = "slide_with_motion"
                prog[-1] = sp
                prog_src_idx[-1] = cur_idx
                continue
        prog.append(sp)
        prog_src_idx.append(cur_idx)

    # Step 4: Multi-head non-local self-attention value propagation across speaker/demo interludes
    if use_attention and len(prog) >= 3:
        _propagate_nonlocal_build_values(prog, on_join=on_join)

    return prog


def _propagate_nonlocal_build_values(
    spans: list[SpanCandidate],
    on_join: Callable[[SpanCandidate, SpanCandidate], None] | None = None,
) -> None:
    """Upgrade incomplete earlier build steps to their attended completed slide across speaker/demo cutaways."""
    for idx_a, idx_b, _weight in compute_nonlocal_build_targets(spans):
        earlier = spans[idx_a]
        later = spans[idx_b]
        if earlier.thumb_bgr is None or later.thumb_bgr is None or later.frame_path is None:
            continue
        if earlier.frame_path == later.frame_path:
            continue
        mask = _intersect_static_masks(earlier.static_mask, later.static_mask, earlier.thumb_bgr.shape[:2])
        if _has_spotlight_region_shift(earlier.thumb_bgr, later.thumb_bgr, mask):
            continue
        if numbers_conflict(earlier.text, later.text):
            fl_a, fl_b = _first_line(earlier.text), _first_line(later.text)
            if numbers_conflict(fl_a, fl_b) or (words_in_common(fl_a, fl_b) or 0.0) < 0.80:
                continue

        we, wl = Counter(words_of(earlier.text)), Counter(words_of(later.text))
        word_contain = (sum((we & wl).values()) / we.total()) if we else 1.0
        ok_edge, containment = monotonic_edge_inclusion(earlier.thumb_bgr, later.thumb_bgr, valid_mask=mask)
        pure_add = _is_purely_additive_visual_build(earlier.thumb_bgr, later.thumb_bgr, mask)
        strict_lex = (
            not numbers_conflict(earlier.text, later.text)
            and bool(we)
            and we.total() < wl.total()
            and not (we - wl)
            and _still_shown_thumb(earlier.thumb_bgr, later.thumb_bgr)
        )
        if strict_lex or (ok_edge and pure_add and containment >= 0.92 and (we.total() < 3 or word_contain >= 0.80)):
            if on_join is not None:
                on_join(earlier, later)
            earlier.crop_box = later.crop_box
            earlier.frame_path = later.frame_path
            earlier.thumb_bgr = later.thumb_bgr
            earlier.phash = later.phash
            earlier.sharpness = later.sharpness
            earlier.static_mask = later.static_mask
            earlier.text = later.text
