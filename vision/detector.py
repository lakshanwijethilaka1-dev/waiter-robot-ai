"""OpenCV ArUco marker detector and 3D pose estimator (distance, offset, yaw)."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from config import VisionConfig
from vision.aruco_generator import get_aruco_dictionary
from vision.calibration import load_or_default_calibration


class ArucoPoseDetector:
    """Detects ArUco markers and computes 3D distance, horizontal alignment error, and yaw."""

    def __init__(self, cfg: VisionConfig) -> None:
        self.cfg = cfg
        self.dictionary = get_aruco_dictionary(cfg.aruco_dict_name)

        if hasattr(cv2.aruco, "DetectorParameters"):
            self.params = cv2.aruco.DetectorParameters()
        else:
            self.params = cv2.aruco.DetectorParameters_create()

        # Tune corner refinement for better distance stability under indoor lighting
        self.params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX

        self._use_new_api = hasattr(cv2.aruco, "ArucoDetector")
        if self._use_new_api:
            self._detector = cv2.aruco.ArucoDetector(self.dictionary, self.params)
        else:
            self._detector = None

        self._cached_shape: Optional[Tuple[int, int]] = None
        self._camera_matrix: Optional[np.ndarray] = None
        self._dist_coeffs: Optional[np.ndarray] = None
        self.calibrated: bool = False

    def _ensure_intrinsics(self, width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
        if self._cached_shape != (width, height) or self._camera_matrix is None:
            mtx, dist, is_cal = load_or_default_calibration(width, height)
            self._camera_matrix = mtx
            self._dist_coeffs = dist
            self.calibrated = is_cal
            self._cached_shape = (width, height)
        return self._camera_matrix, self._dist_coeffs

    def reload_calibration(self) -> None:
        self._cached_shape = None

    def _marker_object_points(self) -> np.ndarray:
        half = self.cfg.marker_size_cm / 2.0
        # Standard ArUco clockwise corner order starting top-left in marker frame
        return np.array(
            [
                [-half, half, 0.0],
                [half, half, 0.0],
                [half, -half, 0.0],
                [-half, -half, 0.0],
            ],
            dtype=np.float32,
        )

    def detect(
        self,
        bgr_frame: np.ndarray,
        target_id: Optional[int] = None,
        annotate: bool = True,
    ) -> Tuple[List[Dict[str, object]], np.ndarray]:
        """Detect ArUco markers, estimate 3D pose in cm, and optionally draw HUD."""
        h, w = bgr_frame.shape[:2]
        camera_matrix, dist_coeffs = self._ensure_intrinsics(w, h)

        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
        if self._use_new_api and self._detector is not None:
            corners_list, ids, _ = self._detector.detectMarkers(gray)
        else:
            corners_list, ids, _ = cv2.aruco.detectMarkers(
                gray, self.dictionary, parameters=self.params
            )

        annotated = bgr_frame.copy() if annotate else bgr_frame
        detections: List[Dict[str, object]] = []

        if annotate:
            # Draw center alignment crosshair
            cx_mid, cy_mid = w // 2, h // 2
            cv2.line(annotated, (cx_mid, cy_mid - 18), (cx_mid, cy_mid + 18), (180, 180, 180), 1)
            cv2.line(annotated, (cx_mid - 18, cy_mid), (cx_mid + 18, cy_mid), (180, 180, 180), 1)

        if ids is None or len(ids) == 0:
            return detections, annotated

        obj_pts = self._marker_object_points()
        solve_flag = getattr(cv2, "SOLVEPNP_IPPE_SQUARE", cv2.SOLVEPNP_ITERATIVE)

        for corners, marker_id_val in zip(corners_list, np.asarray(ids).flatten()):
            marker_id = int(marker_id_val)
            img_pts = corners.reshape((4, 2)).astype(np.float32)

            center_x = float(np.mean(img_pts[:, 0]))
            center_y = float(np.mean(img_pts[:, 1]))
            # Normalized horizontal error: -1.0 (far left) .. 0.0 (centered) .. +1.0 (far right)
            x_error = (center_x - (w / 2.0)) / (w / 2.0)

            ok, rvec, tvec = cv2.solvePnP(
                obj_pts,
                img_pts,
                camera_matrix,
                dist_coeffs,
                flags=solve_flag,
            )
            if ok:
                tx, ty, tz = float(tvec[0][0]), float(tvec[1][0]), float(tvec[2][0])
                distance_cm = math.sqrt(tx * tx + ty * ty + tz * tz)
                rot_mtx, _ = cv2.Rodrigues(rvec)
                yaw_deg = math.degrees(math.atan2(rot_mtx[0, 2], rot_mtx[2, 2]))
            else:
                # Fallback distance estimate from apparent pixel perimeter
                perim_px = float(cv2.arcLength(img_pts, True))
                avg_side_px = max(1.0, perim_px / 4.0)
                distance_cm = (self.cfg.marker_size_cm * float(camera_matrix[0, 0])) / avg_side_px
                yaw_deg = 0.0

            det = {
                "id": marker_id,
                "distance_cm": round(distance_cm, 1),
                "x_error": round(x_error, 3),
                "yaw_deg": round(yaw_deg, 1),
                "center_px": [round(center_x, 1), round(center_y, 1)],
            }
            detections.append(det)

            if annotate:
                is_target = target_id is not None and marker_id == target_id
                color = (0, 230, 118) if is_target else (255, 196, 0)
                pts_int = img_pts.astype(np.int32).reshape((-1, 1, 2))
                cv2.polylines(annotated, [pts_int], True, color, 3 if is_target else 2)
                if ok:
                    try:
                        cv2.drawFrameAxes(
                            annotated,
                            camera_matrix,
                            dist_coeffs,
                            rvec,
                            tvec,
                            self.cfg.marker_size_cm * 0.5,
                        )
                    except Exception:
                        pass

                tag = f"ID:{marker_id} {det['distance_cm']:.0f}cm err:{det['x_error']:+.2f}"
                tx_px = max(8, int(img_pts[0][0]))
                ty_px = max(24, int(img_pts[0][1]) - 10)
                cv2.putText(
                    annotated,
                    tag,
                    (tx_px, ty_px),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.58,
                    color,
                    2,
                    cv2.LINE_AA,
                )

        detections.sort(key=lambda d: d["distance_cm"])
        return detections, annotated
