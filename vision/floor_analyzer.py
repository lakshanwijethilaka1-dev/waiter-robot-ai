"""OpenCV visual free-space & ambient brightness analyzer using the Phone/Tablet camera."""

from __future__ import annotations

from typing import Dict

import cv2
import numpy as np


def analyze_scene_and_floor(bgr_frame: np.ndarray) -> Dict[str, float | bool]:
    """Analyze ambient brightness (for auto-torch) and left/right floor clutter bias.

    Returns:
      - brightness (0..255): mean luminance; < 55 suggests turning on Phone/Tablet torch
      - low_light (bool): True when scene is dim
      - visual_free_bias (-1.0..+1.0): negative = left side clearer, positive = right side clearer
    """
    gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    brightness = float(np.mean(gray))

    # Inspect lower 40% of camera frame (floor corridor ahead of robot)
    roi = gray[int(h * 0.60) :, :]
    edges = cv2.Canny(roi, 50, 140)
    mid = w // 2
    left_clutter = float(np.mean(edges[:, :mid])) + 1e-3
    right_clutter = float(np.mean(edges[:, mid:])) + 1e-3

    # Positive bias -> right has LESS clutter (freer to bypass right)
    total = left_clutter + right_clutter
    visual_free_bias = (left_clutter - right_clutter) / total

    return {
        "brightness": round(brightness, 1),
        "low_light": brightness < 55.0,
        "visual_free_bias": round(float(max(-1.0, min(1.0, visual_free_bias))), 3),
    }
