"""Chessboard camera calibration utility and default pinhole intrinsic estimator."""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

import cv2
import numpy as np

from config import CALIBRATION_FILE


def default_camera_intrinsics(width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
    """Estimate pinhole camera matrix (~62 deg horizontal FOV, typical phone/tablet camera)."""
    focal = 0.85 * float(max(width, height))
    cx = width / 2.0
    cy = height / 2.0
    camera_matrix = np.array(
        [
            [focal, 0.0, cx],
            [0.0, focal, cy],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    dist_coeffs = np.zeros((5, 1), dtype=np.float64)
    return camera_matrix, dist_coeffs


def load_or_default_calibration(
    width: int = 640,
    height: int = 480,
    calib_path: Path = CALIBRATION_FILE,
) -> Tuple[np.ndarray, np.ndarray, bool]:
    """Load calibrated intrinsics if available, scaling if frame dimensions differ."""
    if calib_path.exists():
        try:
            data = np.load(str(calib_path))
            mtx = data["camera_matrix"].astype(np.float64)
            dist = data["dist_coeffs"].astype(np.float64)
            cal_w = int(data.get("image_width", width))
            cal_h = int(data.get("image_height", height))
            if cal_w > 0 and cal_h > 0 and (cal_w != width or cal_h != height):
                sx = width / float(cal_w)
                sy = height / float(cal_h)
                mtx = mtx.copy()
                mtx[0, 0] *= sx
                mtx[0, 2] *= sx
                mtx[1, 1] *= sy
                mtx[1, 2] *= sy
            return mtx, dist, True
        except Exception:
            pass
    mtx, dist = default_camera_intrinsics(width, height)
    return mtx, dist, False


class ChessboardCalibrator:
    """Collects chessboard frames (from phone/tablet or webcam) and computes lens calibration."""

    def __init__(
        self,
        inner_cols: int = 9,
        inner_rows: int = 6,
        square_size_cm: float = 2.4,
    ) -> None:
        self.pattern_size = (inner_cols, inner_rows)
        self.square_size_cm = square_size_cm
        self.obj_points: List[np.ndarray] = []
        self.img_points: List[np.ndarray] = []
        self.image_size: Tuple[int, int] | None = None

        objp = np.zeros((inner_cols * inner_rows, 3), np.float32)
        objp[:, :2] = np.mgrid[0:inner_cols, 0:inner_rows].T.reshape(-1, 2)
        self._template_objp = objp * float(square_size_cm)

    def add_frame(self, bgr_frame: np.ndarray) -> Tuple[bool, np.ndarray]:
        """Try to detect chessboard corners on a frame and store sample if valid."""
        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
        found, corners = cv2.findChessboardCorners(
            gray,
            self.pattern_size,
            cv2.CALIB_CB_ADAPTIVE_THRESH + cv2.CALIB_CB_NORMALIZE_IMAGE,
        )
        vis = bgr_frame.copy()
        if found:
            criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)
            refined = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
            self.obj_points.append(self._template_objp.copy())
            self.img_points.append(refined)
            self.image_size = (gray.shape[1], gray.shape[0])
            cv2.drawChessboardCorners(vis, self.pattern_size, refined, found)
        return bool(found), vis

    def calibrate_and_save(self, out_path: Path = CALIBRATION_FILE) -> dict:
        """Compute camera_matrix & dist_coeffs from collected samples and save to disk."""
        if len(self.img_points) < 4 or self.image_size is None:
            raise ValueError(
                f"Need at least 4 valid chessboard captures (currently have {len(self.img_points)})."
            )

        rms_err, mtx, dist, _, _ = cv2.calibrateCamera(
            self.obj_points,
            self.img_points,
            self.image_size,
            None,
            None,
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            str(out_path),
            camera_matrix=mtx,
            dist_coeffs=dist,
            rms_error=rms_err,
            image_width=self.image_size[0],
            image_height=self.image_size[1],
        )
        return {
            "samples": len(self.img_points),
            "rms_error": round(float(rms_err), 4),
            "saved_to": str(out_path),
        }
