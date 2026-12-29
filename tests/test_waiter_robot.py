"""Automated end-to-end tests for Waiter Robot AI (Vision, Calibration, PID, Voice, State Machine, Web API)."""

from __future__ import annotations

import cv2
from fastapi.testclient import TestClient
import numpy as np

from app import app
from config import RobotConfig
from core.state_machine import RobotState, WaiterRobotController
from vision.aruco_generator import get_aruco_dictionary, render_chessboard_image
from vision.calibration import ChessboardCalibrator
from vision.detector import ArucoPoseDetector
from voice.voice_assistant import parse_voice_command


def _synthetic_marker_frame(
    marker_id: int = 2,
    marker_px: int = 130,
    center_x: int = 320,
    center_y: int = 240,
    width: int = 640,
    height: int = 480,
) -> np.ndarray:
    """Create a synthetic camera frame containing an ArUco marker at a given pixel location."""
    frame = np.full((height, width, 3), 235, dtype=np.uint8)
    dictionary = get_aruco_dictionary("DICT_4X4_50")
    marker = cv2.aruco.generateImageMarker(dictionary, marker_id, marker_px)
    marker_bgr = cv2.cvtColor(marker, cv2.COLOR_GRAY2BGR)

    x0 = max(20, min(width - marker_px - 20, center_x - marker_px // 2))
    y0 = max(20, min(height - marker_px - 20, center_y - marker_px // 2))
    frame[y0 : y0 + marker_px, x0 : x0 + marker_px] = marker_bgr
    return frame


def test_aruco_pose_detection_center_and_offset():
    cfg = RobotConfig()
    detector = ArucoPoseDetector(cfg.vision)

    # Marker shifted right of center -> positive x_error
    frame_right = _synthetic_marker_frame(marker_id=2, marker_px=110, center_x=470)
    dets_r, _ = detector.detect(frame_right, target_id=2, annotate=True)
    assert len(dets_r) == 1
    assert dets_r[0]["id"] == 2
    assert dets_r[0]["x_error"] > 0.35
    assert dets_r[0]["distance_cm"] > 45.0

    # Marker close to camera -> small distance_cm
    frame_close = _synthetic_marker_frame(marker_id=2, marker_px=260, center_x=320)
    dets_c, _ = detector.detect(frame_close, target_id=2, annotate=False)
    assert len(dets_c) == 1
    assert abs(dets_c[0]["x_error"]) < 0.05
    assert dets_c[0]["distance_cm"] < 40.0


def test_chessboard_calibration_detection():
    chess_gray = render_chessboard_image(inner_cols=9, inner_rows=6, square_px=45, margin_px=40)
    chess_bgr = cv2.cvtColor(chess_gray, cv2.COLOR_GRAY2BGR)
    calibrator = ChessboardCalibrator(inner_cols=9, inner_rows=6)
    found, _ = calibrator.add_frame(chess_bgr)
    assert found is True
    assert len(calibrator.img_points) == 1


def test_sinhala_singlish_and_english_voice_commands():
    assert parse_voice_command("මේස අංක 2 වෙත යන්න")["intent"] == "GOTO_TABLE"
    assert parse_voice_command("මේස අංක 2 වෙත යන්න")["target_id"] == 2
    assert parse_voice_command("දෙවන මේසයට යන්න")["target_id"] == 2
    assert parse_voice_command("Go to table three")["target_id"] == 3
    assert parse_voice_command("mesa 4")["target_id"] == 4
    assert parse_voice_command("කුස්සියට එන්න")["intent"] == "RETURN_HOME"
    assert parse_voice_command("නවතින්න")["intent"] == "EMERGENCY_STOP"
    assert parse_voice_command("ස්තූතියි")["intent"] == "CONFIRM_PICKUP"


def test_full_state_machine_lifecycle():
    cfg = RobotConfig()
    ctrl = WaiterRobotController(cfg)
    assert ctrl.state == RobotState.IDLE

    # 1. Voice command dispatches to Table 2
    res = ctrl.handle_voice_transcript("මේස අංක 2 වෙත යන්න")
    assert res["ok"] is True
    assert ctrl.state == RobotState.NAVIGATING_TO_TABLE
    assert ctrl.target_id == 2

    # 2. Feed far marker shifted right -> robot steers right (left wheel faster than right wheel)
    ctrl.process_bgr_frame(_synthetic_marker_frame(marker_id=2, marker_px=95, center_x=460))
    ctrl.step_control_once()
    assert ctrl.state == RobotState.NAVIGATING_TO_TABLE
    assert ctrl.motors.left_speed > ctrl.motors.right_speed

    # 3. Simulate sudden obstacle at 20 cm -> brakes & enters OBSTACLE_PAUSED
    for _ in range(5):
        ctrl.ultrasonic.set_simulated_distance(20.0)
        ctrl.ultrasonic.read_distance_cm()
    ctrl.step_control_once()
    assert ctrl.state == RobotState.OBSTACLE_PAUSED
    assert ctrl.motors.left_speed == 0.0 and ctrl.motors.right_speed == 0.0

    # 4. Clear obstacle & feed close Table 2 marker -> arrives and waits at table
    for _ in range(5):
        ctrl.ultrasonic.set_simulated_distance(180.0)
        ctrl.ultrasonic.read_distance_cm()
    ctrl.process_bgr_frame(_synthetic_marker_frame(marker_id=2, marker_px=260, center_x=320))
    ctrl.step_control_once()
    assert ctrl.state == RobotState.WAITING_AT_TABLE

    # 5. Customer says "ස්තූතියි" -> returns to Kitchen (ID 0) -> arrives -> IDLE
    ctrl.handle_voice_transcript("ස්තූතියි")
    assert ctrl.state == RobotState.RETURNING_HOME
    assert ctrl.target_id == 0

    ctrl.process_bgr_frame(_synthetic_marker_frame(marker_id=0, marker_px=260, center_x=320))
    ctrl.step_control_once()
    assert ctrl.state == RobotState.IDLE


def test_web_api_and_camera_websocket():
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "Waiter Robot AI" in r.text

        m = client.get("/markers")
        assert m.status_code == 200

        # Stream a JPEG frame over WebSocket just like the Phone/Tablet browser does
        frame = _synthetic_marker_frame(marker_id=1, marker_px=120, center_x=320)
        _, jpg = cv2.imencode(".jpg", frame)
        with client.websocket_connect("/ws/camera") as ws:
            ws.send_bytes(jpg.tobytes())
            ack = ws.receive_json()
            assert ack["ok"] is True
            assert ack["detections"] == 1

        status = client.get("/api/status").json()
        assert any(d["id"] == 1 for d in status["detections"])
