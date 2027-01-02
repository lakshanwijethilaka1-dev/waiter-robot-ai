"""OpenCV 3-Zone Visual Corridor, Forward Obstacle & Ambient Brightness Analyzer ("Robot's Eyes").

Turns the Phone/Tablet Camera into Robot Siri's real-time forward eyes:
  1. Masks out detected ArUco destination markers so target table signs are never mistaken for obstacles.
  2. Splits the lower forward corridor (56%..96% height) into 3 zones: LEFT, CENTER, RIGHT.
  3. Computes free-space % per zone, visual obstacle detection directly ahead (chair, wall, table leg, person),
     estimated visual clearance distance (cm), safest steering bias (-1.0 left .. +1.0 right), and low-light auto-torch.
"""

from __future__ import annotations

from typing import Dict, List, Optional

import cv2
import numpy as np


def analyze_scene_and_floor(
    bgr_frame: np.ndarray,
    detections: Optional[List[Dict[str, object]]] = None,
) -> Dict[str, float | bool | str]:
    """Analyze ambient brightness, 3-zone forward corridor clearance, and visual obstacles ahead."""
    gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    brightness = float(np.mean(gray))

    # Build a mask excluding any detected ArUco markers (markers are navigation signs, not obstacles!)
    marker_mask = np.ones((h, w), dtype=np.uint8) * 255
    if detections:
        for det in detections:
            corners = det.get("corners")
            if corners:
                try:
                    pts = np.array(corners, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.fillPoly(marker_mask, [pts], 0)
                except Exception:
                    pass

    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges_full = cv2.Canny(blur, 48, 135)
    edges_full = cv2.bitwise_and(edges_full, marker_mask)

    y_top = int(h * 0.56)
    roi_edges = edges_full[y_top:, :]
    roi_gray = blur[y_top:, :]
    roi_mask = marker_mask[y_top:, :]
    rh, rw = roi_edges.shape[:2]
    third = max(1, rw // 3)

    left_clutter = float(np.mean(roi_edges[:, :third])) + 1e-3
    center_clutter = float(np.mean(roi_edges[:, third : 2 * third])) + 1e-3
    right_clutter = float(np.mean(roi_edges[:, 2 * third :])) + 1e-3

    # Immediate close-range path box (bottom-center 68%..97% height, 30%..70% width)
    near_y = int(rh * 0.30)
    x_c1, x_c2 = int(rw * 0.30), int(rw * 0.70)
    near_edges = float(np.mean(roi_edges[near_y:, x_c1:x_c2]))
    near_mask_cov = float(np.mean(roi_mask[near_y:, x_c1:x_c2])) / 255.0

    # Compare upper-corridor vs immediate bottom reference floor luminance contrast for large solid obstacles
    ref_patch = roi_gray[int(rh * 0.72) :, int(rw * 0.35) : int(rw * 0.65)]
    mid_patch = roi_gray[: int(rh * 0.62), x_c1:x_c2]
    lum_jump = abs(float(np.mean(mid_patch)) - float(np.mean(ref_patch))) if (ref_patch.size and mid_patch.size) else 0.0
    tex_std = float(np.std(roi_gray[near_y:, x_c1:x_c2])) if roi_gray[near_y:, x_c1:x_c2].size else 0.0

    # Convert clutter density (0..~45) into intuitive 0..100% zone clearance
    left_clear_pct = round(max(0.0, min(100.0, 100.0 - left_clutter * 2.4)), 1)
    center_clear_pct = round(max(0.0, min(100.0, 100.0 - max(center_clutter, near_edges) * 2.5)), 1)
    right_clear_pct = round(max(0.0, min(100.0, 100.0 - right_clutter * 2.4)), 1)

    # Detect visual obstacle directly ahead when non-marker clutter/object blocks the near-center floor path
    visual_obstacle_ahead = bool(
        near_mask_cov > 0.65
        and (
            near_edges >= 28.0
            or (near_edges >= 18.0 and tex_std >= 38.0)
            or (lum_jump >= 62.0 and near_edges >= 12.0)
        )
    )
    visual_slow_ahead = bool(
        not visual_obstacle_ahead
        and near_mask_cov > 0.65
        and (near_edges >= 17.5 or center_clutter >= 19.0)
    )

    if visual_obstacle_ahead:
        visual_clearance_cm = 26.0
    elif visual_slow_ahead:
        visual_clearance_cm = 52.0
    else:
        visual_clearance_cm = 180.0

    # Compute 9-column floor path profile to recognize the clearest walkable path center (-1.0 left .. +1.0 right)
    n_cols = 9
    col_w = max(1, rw // n_cols)
    ref_luma = float(np.mean(ref_patch)) if ref_patch.size else brightness
    col_weights: List[float] = []
    for ci in range(n_cols):
        cx0 = ci * col_w
        cx1 = rw if ci == n_cols - 1 else (ci + 1) * col_w
        c_edges = float(np.mean(roi_edges[:, cx0:cx1]))
        c_luma_diff = abs(float(np.mean(roi_gray[:, cx0:cx1])) - ref_luma)
        # Prefer columns matching floor luminance with low edge clutter and slight forward-center continuity prior
        center_prior = 1.0 - 0.18 * abs((ci - 4) / 4.0)
        score = max(0.05, (100.0 - c_edges * 2.3 - c_luma_diff * 0.45)) * center_prior
        col_weights.append(score)

    best_col = int(np.argmax(col_weights))
    w_sum = sum(col_weights) or 1.0
    weighted_col = sum(i * col_weights[i] for i in range(n_cols)) / w_sum
    # Blend sharpest open lane (60%) + weighted corridor centroid (40%) into [-1.0, +1.0]
    blended_col = 0.60 * best_col + 0.40 * weighted_col
    path_center_x = round(float(max(-1.0, min(1.0, (blended_col - 4.0) / 4.0))), 3)

    # Positive bias -> right side has LESS clutter (safer to steer/bypass right)
    total_lr = left_clutter + right_clutter
    visual_free_bias = (left_clutter - right_clutter) / total_lr
    preferred_dir = "right" if (visual_free_bias >= 0.0) else "left"

    return {
        "brightness": round(brightness, 1),
        "low_light": brightness < 55.0,
        "visual_free_bias": round(float(max(-1.0, min(1.0, visual_free_bias))), 3),
        "path_center_x": path_center_x,
        "left_clear_pct": left_clear_pct,
        "center_clear_pct": center_clear_pct,
        "right_clear_pct": right_clear_pct,
        "visual_obstacle_ahead": visual_obstacle_ahead,
        "visual_slow_ahead": visual_slow_ahead,
        "visual_clearance_cm": visual_clearance_cm,
        "preferred_dir": preferred_dir,
    }


def annotate_vision_corridor(annotated: np.ndarray, scene: Dict[str, object]) -> None:
    """Draw 3-zone camera eye corridor status (LEFT / CENTER / RIGHT) and live PATH steering arrow onto OpenCV HUD."""
    h, w = annotated.shape[:2]
    y1, y2 = int(h * 0.76), h - 6
    third = w // 3
    blocked_center = bool(scene.get("visual_obstacle_ahead", False))
    zones = [
        ("L", 6, third - 4, float(scene.get("left_clear_pct", 100.0)), False),
        (
            "PATH",
            third + 2,
            2 * third - 2,
            float(scene.get("center_clear_pct", 100.0)),
            blocked_center,
        ),
        ("R", 2 * third + 4, w - 6, float(scene.get("right_clear_pct", 100.0)), False),
    ]
    for label, x1, x2, pct, blocked in zones:
        color = (0, 0, 255) if (blocked or pct < 35.0) else ((0, 190, 255) if pct < 62.0 else (80, 220, 100))
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 1)
        cv2.putText(
            annotated,
            f"{label}:{int(pct)}%",
            (x1 + 6, y2 - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.40,
            color,
            1,
            cv2.LINE_AA,
        )

    # Draw live autonomous path steering vector arrow from robot center-bottom toward detected open floor path
    px_norm = float(scene.get("path_center_x", 0.0))
    if blocked_center:
        px_norm = 0.68 if str(scene.get("preferred_dir", "right")) == "right" else -0.68
    start_pt = (w // 2, h - 10)
    end_pt = (int(w * 0.5 + px_norm * (w * 0.34)), int(h * 0.64))
    arrow_col = (0, 165, 255) if blocked_center else (90, 255, 120)
    cv2.arrowedLine(annotated, start_pt, end_pt, arrow_col, 2, tipLength=0.22)
