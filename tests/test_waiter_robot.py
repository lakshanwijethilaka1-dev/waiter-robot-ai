"""End-to-end tests for Waiter Robot AI (ArUco Pose, Calibration, Obstacle Bypass, Phone/Tablet Sensors, QR/Webhook Order Queue)."""

from __future__ import annotations

from pathlib import Path
import cv2
from fastapi.testclient import TestClient
import numpy as np

from app import app, robot
from config import RobotConfig
from core.state_machine import RobotState, WaiterRobotController
from orders.order_manager import OrderManager
from vision.aruco_generator import get_aruco_dictionary, render_chessboard_image
from vision.calibration import ChessboardCalibrator
from vision.detector import ArucoPoseDetector
from voice.voice_assistant import parse_voice_command


def _synthetic_marker_frame(
    marker_id: int = 2,
    marker_px: int = 130,
    center_x: int = 320,
    center_y: int = 240,
    bg_brightness: int = 235,
    width: int = 640,
    height: int = 480,
) -> np.ndarray:
    frame = np.full((height, width, 3), bg_brightness, dtype=np.uint8)
    dictionary = get_aruco_dictionary("DICT_4X4_50")
    marker = cv2.aruco.generateImageMarker(dictionary, marker_id, marker_px)
    # Keep white quiet zone around marker so ArUco detects even in dark scenes
    bordered = cv2.copyMakeBorder(marker, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
    marker_bgr = cv2.cvtColor(bordered, cv2.COLOR_GRAY2BGR)
    bh, bw = marker_bgr.shape[:2]

    x0 = max(4, min(width - bw - 4, center_x - bw // 2))
    y0 = max(4, min(height - bh - 4, center_y - bh // 2))
    frame[y0 : y0 + bh, x0 : x0 + bw] = marker_bgr
    return frame


def test_aruco_pose_detection_center_and_offset():
    cfg = RobotConfig()
    detector = ArucoPoseDetector(cfg.vision)

    frame_right = _synthetic_marker_frame(marker_id=2, marker_px=110, center_x=470)
    dets_r, _ = detector.detect(frame_right, target_id=2, annotate=True)
    assert len(dets_r) == 1
    assert dets_r[0]["id"] == 2
    assert dets_r[0]["x_error"] > 0.35
    assert dets_r[0]["distance_cm"] > 45.0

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
    assert parse_voice_command("මේස අංක 2 වෙත යන්න")["target_id"] == 2
    assert parse_voice_command("දෙවන මේසයට යන්න")["target_id"] == 2
    assert parse_voice_command("Go to table three")["target_id"] == 3
    assert parse_voice_command("mesa 4")["target_id"] == 4
    assert parse_voice_command("කුස්සියට එන්න")["intent"] == "RETURN_HOME"
    assert parse_voice_command("නවතින්න")["intent"] == "EMERGENCY_STOP"
    assert parse_voice_command("ස්තූතියි")["intent"] == "CONFIRM_PICKUP"


def test_imu_obstacle_bypass_and_accelerometer_bump_guard(tmp_path: Path):
    cfg = RobotConfig()
    cfg.navigation.bypass_wait_sec = 1.0
    ctrl = WaiterRobotController(cfg)
    ctrl.orders = OrderManager(db_path=tmp_path / "orders.json")

    ctrl.dispatch_to_destination(2)
    ctrl.ingest_phone_sensors({"heading_deg": 100.0, "roll_deg": 2.0, "accel_g": 0.2})

    # Simulate obstacle at 20 cm -> initially pauses
    for _ in range(5):
        ctrl.ultrasonic.set_simulated_distance(20.0)
        ctrl.ultrasonic.read_distance_cm()

    ctrl.step_control_once(now=10.0)
    assert ctrl.state == RobotState.OBSTACLE_PAUSED

    # After 1.2s (>= bypass_wait_sec), enters active BYPASSING_OBSTACLE TURN_AWAY
    ctrl.step_control_once(now=11.2)
    assert ctrl.latest_nav_info["action"] == "BYPASSING_OBSTACLE"
    assert ctrl.latest_nav_info["bypass_phase"] == "TURN_AWAY"

    # Phone IMU gyroscope reports robot turned 45 degrees (100 -> 145) & front is now clear!
    ctrl.ingest_phone_sensors({"heading_deg": 145.0, "roll_deg": 1.0, "accel_g": 0.2})
    for _ in range(5):
        ctrl.ultrasonic.set_simulated_distance(180.0)
        ctrl.ultrasonic.read_distance_cm()

    ctrl.step_control_once(now=11.4)
    assert ctrl.latest_nav_info["action"] == "BYPASSING_OBSTACLE"
    assert ctrl.latest_nav_info["bypass_phase"] == "PASS_FORWARD"

    # Simulate physical bump detected by Phone/Tablet 3-axis accelerometer (2.8g)
    reply = ctrl.ingest_phone_sensors({"heading_deg": 145.0, "accel_g": 2.8, "impact": True})
    assert reply["state"] == RobotState.EMERGENCY_STOP.value
    assert ctrl.motors.left_speed == 0.0 and ctrl.motors.right_speed == 0.0


def test_dark_scene_auto_torch_and_webhook_fifo_order_queue(tmp_path: Path):
    robot.orders = OrderManager(db_path=tmp_path / "web_orders.json")
    robot.reset_to_idle()

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/menu?table=2").status_code == 200
        assert client.get("/kitchen").status_code == 200
        assert client.get("/markers").status_code == 200

        # Send a dark frame -> server should recommend turning on Phone/Tablet LED Torch!
        dark_frame = _synthetic_marker_frame(marker_id=1, marker_px=120, bg_brightness=20)
        _, jpg = cv2.imencode(".jpg", dark_frame)
        with client.websocket_connect("/ws/camera") as ws_cam:
            ws_cam.send_bytes(jpg.tobytes())
            ack = ws_cam.receive_json()
            assert ack["ok"] is True

        with client.websocket_connect("/ws/sensors") as ws_sen:
            ws_sen.send_json({"heading_deg": 90.0, "battery_pct": 88, "charging": True})
            sen_ack = ws_sen.receive_json()
            assert sen_ack["recommend_torch"] is True

        # Webhook Order #1 for Table 2 (auto_dispatch=True) -> dispatches immediately!
        w1 = client.post(
            "/api/webhook/order",
            json={"table_id": 2, "items": [{"name": "Chicken Kottu", "qty": 2}], "auto_dispatch": True},
        ).json()
        assert w1["ok"] is True
        assert w1["dispatched_immediately"] is True
        assert robot.state == RobotState.NAVIGATING_TO_TABLE
        assert robot.target_id == 2

        # Webhook Order #2 for Table 3 while busy -> queued safely in FIFO order!
        w2 = client.post(
            "/api/webhook/order",
            json={"table_id": 3, "items": [{"name": "Seafood Fried Rice", "qty": 1}], "auto_dispatch": True},
        ).json()
        assert w2["ok"] is True
        assert w2["dispatched_immediately"] is False
        assert robot.target_id == 2

        # Arrive at Table 2 -> confirm pickup -> arrive back at Kitchen (ID 0) -> auto-dispatches Table 3!
        robot.process_bgr_frame(_synthetic_marker_frame(marker_id=2, marker_px=260))
        robot.step_control_once()
        assert robot.state == RobotState.WAITING_AT_TABLE

        client.post("/api/confirm_pickup")
        assert robot.state == RobotState.RETURNING_HOME

        robot.process_bgr_frame(_synthetic_marker_frame(marker_id=0, marker_px=260))
        robot.step_control_once()
        # Because Table 3 was queued READY_FOR_ROBOT, returning to kitchen auto-dispatches Table 3!
        assert robot.state == RobotState.NAVIGATING_TO_TABLE
        assert robot.target_id == 3


def test_full_56_item_menu_and_voice_ordering_across_all_surfaces(tmp_path: Path):
    robot.orders = OrderManager(db_path=tmp_path / "siri_voice_orders.json")
    robot.reset_to_idle()

    with TestClient(app) as client:
        menu_res = client.get("/api/menu").json()
        assert menu_res["ok"] is True
        assert menu_res["count"] == 56

        # 1. Customer says "මෙනු එක පෙන්නන්න" -> opens all-56-foods menu
        r_open = client.post(
            "/api/voice_audio",
            data={"text_hint": "මෙනු එක පෙන්නන්න", "surface": "robot_head", "table_id": "5"},
        ).json()
        assert r_open["ui_action"] == "OPEN_MENU"

        # 2. Customer says "චිකන් කොත්තු දෙකයි කිරි තේ එකයි දාන්න" -> adds both items to cart!
        r_add = client.post(
            "/api/voice_audio",
            data={"text_hint": "චිකන් කොත්තු දෙකයි කිරි තේ එකයි දාන්න", "surface": "menu", "table_id": "5"},
        ).json()
        assert r_add["intent"] == "ADD_TO_CART"
        added_ids = {i["id"]: i["qty"] for i in r_add["cart_add"]}
        assert added_ids.get("chicken_kottu") == 2
        assert added_ids.get("kiri_tea") == 1

        # 3. Customer says "ඕඩර් එක දාන්න" -> submits order for Table 5!
        import json
        r_place = client.post(
            "/api/voice_audio",
            data={
                "text_hint": "ඕඩර් එක දාන්න",
                "surface": "menu",
                "table_id": "5",
                "cart": json.dumps([{"id": "chicken_kottu", "qty": 2}, {"id": "kiri_tea", "qty": 1}]),
            },
        ).json()
        assert r_place["clear_cart"] is True
        assert r_place["order"]["table_id"] == 5

        # 4. Chef in Kitchen says "මේස 5 කෑම සූදානම් යවන්න" -> dispatches Robot Siri to Table 5!
        r_kds = client.post(
            "/api/voice_audio",
            data={"text_hint": "මේස 5 කෑම සූදානම් යවන්න", "surface": "kitchen"},
        ).json()
        assert r_kds["intent"] == "KITCHEN_DISPATCH"
        assert robot.state == RobotState.NAVIGATING_TO_TABLE
        assert robot.target_id == 5


def test_http_camera_aruco_fallback_and_welcome_voice():
    """Verify Android self-signed HTTPS HTTP fallbacks for camera ArUco vision, sensors, and Male Robot Voice."""
    with TestClient(app) as client:
        # Synthesize an image with ArUco Marker ID 2 and upload via HTTP POST /api/camera_frame
        aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        marker = cv2.aruco.generateImageMarker(aruco_dict, 2, 180)
        canvas = np.full((360, 480), 240, dtype=np.uint8)
        canvas[90:270, 150:330] = marker
        bgr = cv2.cvtColor(canvas, cv2.COLOR_GRAY2BGR)
        _, jpg = cv2.imencode(".jpg", bgr)

        res = client.post("/api/camera_frame", content=jpg.tobytes()).json()
        assert res["ok"] is True
        assert any(d["id"] == 2 for d in res["detections"])

        snap = client.get("/api/camera_latest.jpg")
        assert snap.status_code == 200
        assert snap.headers["content-type"].startswith("image/jpeg")

        s_res = client.post("/api/sensors", json={"heading_deg": 120.0, "battery_pct": 88}).json()
        assert s_res["ok"] is True

        w_res = client.post("/api/voice_welcome").json()
        assert w_res["ok"] is True
        assert "සිරිදේවි හෝටලය" in w_res["reply"]


def test_free_tables_full_voice_control_and_deep_clear_sinhala_speech():
    """Verify real-time free-table finder, full voice UI commands, colloquial food aliases, and Sinhala diction normalizer."""
    from voice.voice_assistant import format_clear_polite_speech

    cleaned_speech = format_clear_polite_speech("Table 2: Order #105 - Rs.900 (1-8)", lang="si")
    assert "මේස අංක 2" in cleaned_speech
    assert "ඇණවුම අංක 105" in cleaned_speech
    assert "රුපියල් 900" in cleaned_speech
    assert "1 සිට 8 දක්වා" in cleaned_speech

    with TestClient(app) as client:
        # Reset tables 1..8 free, then occupy Table 1 and Table 2
        for t in range(1, 9):
            client.post(f"/api/tables/{t}/occupancy", json={"occupied": False})
        client.post("/api/tables/1/occupancy", json={"occupied": True})
        client.post("/api/tables/2/occupancy", json={"occupied": True})

        # 1. Guest asks which tables are free
        r_free = client.post("/api/voice_audio", data={"text_hint": "ෆ්‍රී මේස මොනවද?", "surface": "robot_head"}).json()
        assert r_free["intent"] == "CHECK_FREE_TABLES"
        assert r_free["set_table"] == 3
        assert 1 not in r_free["table_availability"]["free_tables"]
        assert 3 in r_free["table_availability"]["free_tables"]
        assert "නිදහස්ව" in r_free["reply"]

        # 2. Guest asks specifically if occupied Table 1 is free
        r_t1 = client.post("/api/voice_audio", data={"text_hint": "මේස 1 ෆ්‍රී ද?", "surface": "robot_head"}).json()
        assert r_t1["intent"] == "CHECK_FREE_TABLES"
        assert "කාර්යබහුලයි" in r_t1["reply"]
        assert r_t1["set_table"] == 3

        # 3. Staff frees Table 1 by voice
        r_mk = client.post("/api/voice_audio", data={"text_hint": "මේස 1 නිදහස් කරන්න", "surface": "kitchen"}).json()
        assert r_mk["intent"] == "MARK_TABLE_FREE"
        assert 1 in r_mk["table_availability"]["free_tables"]

        # 4. Colloquial food alias ("චිකන් බත් දෙකක්" matching "චිකන් බත් එක"), price check, category filter, item removal & torch control
        r_add = client.post("/api/voice_audio", data={"text_hint": "චිකන් බත් දෙකක්", "surface": "menu"}).json()
        assert r_add["intent"] == "ADD_TO_CART"
        assert r_add["cart_add"][0]["id"] == "chicken_bath"
        assert r_add["cart_add"][0]["qty"] == 2

        r_price = client.post("/api/voice_audio", data={"text_hint": "චිකන් කොත්තු මිල කීයද?", "surface": "menu"}).json()
        assert r_price["intent"] == "ASK_PRICE"
        assert "900" in r_price["reply"]

        r_flt = client.post("/api/voice_audio", data={"text_hint": "කොත්තු වර්ග පෙන්නන්න", "surface": "menu"}).json()
        assert r_flt["intent"] == "FILTER_MENU"
        assert r_flt["filter_query"] == "Kottu"

        r_rem = client.post("/api/voice_audio", data={"text_hint": "චිකන් බත් අයින් කරන්න", "surface": "menu"}).json()
        assert r_rem["intent"] == "REMOVE_FROM_CART"
        assert "chicken_bath" in r_rem["cart_remove"]

        r_dev = client.post("/api/voice_audio", data={"text_hint": "ටෝච් එක දාන්න", "surface": "robot_head"}).json()
        assert r_dev["intent"] == "DEVICE_CONTROL"
        assert r_dev["ui_action"] == "TORCH_ON"


def test_sinhala_stt_phonetic_menu_matching_and_no_double_echo_seq():
    """Verify Google STT (si-LK) non-ZWJ / non-retroflex spellings match all 56 foods and never trigger double-echo seq bumps."""
    with TestClient(app) as client:
        seq_before = int(client.get("/api/status").json()["speech"]["seq"])

        # 1. Google STT variation "මෙනූ එක" -> opens menu without bumping telemetry speech.seq
        r_menu = client.post("/api/voice_audio", data={"text_hint": "මෙනූ එක", "surface": "robot_head"}).json()
        assert r_menu["intent"] == "OPEN_MENU"
        assert r_menu["ui_action"] == "OPEN_MENU"

        # 2. Google STT non-retroflex & non-ZWJ food variations (එලවලු, මාලු, ෆ්රයිඩ්, ඉදිආප්ප, උලුදු, ආප්ප)
        stt_cases = [
            ("එලවලු බත් දෙකක්", "elawalu_bath", 2),
            ("මාලු කරි එකයි", "maalu_curry", 1),
            ("චිකන් ෆ්රයිඩ් රයිස් එකක්", "chicken_fried_rice", 1),
            ("ඉදිආප්ප දෙකක්", "idi_appa", 2),
            ("උලුදු වඩේ තුනක්", "uludu_wade", 3),
            ("ආප්ප දෙකක්", "appa", 2),
        ]
        for phrase, expected_id, expected_qty in stt_cases:
            res = client.post("/api/voice_audio", data={"text_hint": phrase, "surface": "robot_head"}).json()
            assert res["intent"] == "ADD_TO_CART", f"Failed intent for {phrase}: {res}"
            assert res["ui_action"] == "OPEN_MENU"
            got = {i["id"]: i["qty"] for i in res["cart_add"]}
            assert got.get(expected_id) == expected_qty, f"Mismatch for {phrase}: {got}"

        # 3. Every single one of the 56 Siridevi Hotel foods must be voice-orderable by Sinhala name!
        menu_items = client.get("/api/menu").json()["menu"]
        assert len(menu_items) == 56
        for item in menu_items:
            parsed = parse_voice_command(f"{item['name_si']} දෙකක්", menu=menu_items, surface="menu")
            assert parsed["intent"] == "ADD_TO_CART", f"Unmatched food: {item['id']} ({item['name_si']})"
            matched_ids = {i["id"] for i in parsed["items"]}
            assert item["id"] in matched_ids, f"Wrong match for {item['name_si']}: {matched_ids}"

        # Verify none of the 7 menu/food voice turns incremented telemetry speech.seq
        assert int(client.get("/api/status").json()["speech"]["seq"]) == seq_before

        # 4. Even voice navigation ("මේස 2ට යන්න") must NOT bump telemetry speech.seq (avoids overlapping <audio> echo)
        robot.reset_to_idle()
        robot.latest_detections = []
        seq_nav_before = int(client.get("/api/status").json()["speech"]["seq"])
        r_go = client.post("/api/voice_audio", data={"text_hint": "මේස 2ට යන්න", "surface": "robot_head"}).json()
        assert r_go["intent"] == "GOTO_TABLE"
        seq_after = int(client.get("/api/status").json()["speech"]["seq"])
        assert seq_after == seq_nav_before
        robot.reset_to_idle()


