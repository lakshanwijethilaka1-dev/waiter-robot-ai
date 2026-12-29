"""Generates printable ArUco markers (ID 0 = Kitchen, IDs 1..4 = Tables) and a calibration chessboard."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import cv2
import numpy as np

from config import MARKERS_DIR, RobotConfig


def get_aruco_dictionary(dict_name: str = "DICT_4X4_50"):
    dict_id = getattr(cv2.aruco, dict_name, cv2.aruco.DICT_4X4_50)
    return cv2.aruco.getPredefinedDictionary(dict_id)


def render_marker_image(
    marker_id: int,
    label_en: str = "",
    dict_name: str = "DICT_4X4_50",
    size_px: int = 500,
    border_px: int = 70,
) -> np.ndarray:
    """Render a high-contrast ArUco marker with required white quiet zone and caption."""
    dictionary = get_aruco_dictionary(dict_name)
    if hasattr(cv2.aruco, "generateImageMarker"):
        core = cv2.aruco.generateImageMarker(dictionary, marker_id, size_px)
    else:
        core = np.zeros((size_px, size_px), dtype=np.uint8)
        cv2.aruco.drawMarker(dictionary, marker_id, size_px, core, 1)

    caption_h = 80
    canvas_h = size_px + 2 * border_px + caption_h
    canvas_w = size_px + 2 * border_px
    canvas = np.full((canvas_h, canvas_w), 255, dtype=np.uint8)
    canvas[border_px : border_px + size_px, border_px : border_px + size_px] = core

    # Thin outer cut guide
    cv2.rectangle(canvas, (4, 4), (canvas_w - 5, canvas_h - 5), 180, 2)

    title = f"ID {marker_id}: {label_en}" if label_en else f"ArUco ID {marker_id}"
    cv2.putText(
        canvas,
        title,
        (border_px, size_px + border_px + 48),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.95,
        0,
        2,
        cv2.LINE_AA,
    )
    return canvas


def render_chessboard_image(
    inner_cols: int = 9,
    inner_rows: int = 6,
    square_px: int = 90,
    margin_px: int = 60,
) -> np.ndarray:
    """Render a printable 10x7 squares (9x6 inner corners) calibration chessboard."""
    squares_x = inner_cols + 1
    squares_y = inner_rows + 1
    board_w = squares_x * square_px
    board_h = squares_y * square_px
    canvas = np.full((board_h + 2 * margin_px, board_w + 2 * margin_px), 255, dtype=np.uint8)

    for r in range(squares_y):
        for c in range(squares_x):
            if (r + c) % 2 == 0:
                y0 = margin_px + r * square_px
                x0 = margin_px + c * square_px
                canvas[y0 : y0 + square_px, x0 : x0 + square_px] = 0

    return canvas


def generate_all_markers(
    cfg: RobotConfig | None = None,
    output_dir: Path = MARKERS_DIR,
) -> List[Path]:
    """Generate PNG files for Kitchen (ID 0), Tables (IDs 1..4), and Chessboard."""
    cfg = cfg or RobotConfig()
    output_dir.mkdir(parents=True, exist_ok=True)
    saved: List[Path] = []

    for marker_id, meta in sorted(cfg.destinations.items()):
        img = render_marker_image(
            marker_id=marker_id,
            label_en=meta["name_en"],
            dict_name=cfg.vision.aruco_dict_name,
        )
        out_path = output_dir / f"aruco_id_{marker_id}.png"
        cv2.imwrite(str(out_path), img)
        saved.append(out_path)

    chess_img = render_chessboard_image()
    chess_path = output_dir / "calibration_chessboard_9x6.png"
    cv2.imwrite(str(chess_path), chess_img)
    saved.append(chess_path)
    return saved


if __name__ == "__main__":
    paths = generate_all_markers()
    print(f"Generated {len(paths)} printable files in {MARKERS_DIR}:")
    for p in paths:
        print(f" - {p}")
