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

        # 1. Customer says "මෙනු එක පෙන්නන්න" -> opens categorized all-56-foods menu with narration
        r_open = client.post(
            "/api/voice_audio",
            data={"text_hint": "මෙනු එක පෙන්නන්න", "surface": "robot_head", "table_id": "5"},
        ).json()
        assert r_open["ui_action"] == "OPEN_MENU_AND_NARRATE"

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

    qty_speech = format_clear_polite_speech("චිකන් කොත්තු 2ක් රු. 950යි", lang="si")
    assert "දෙකක්" in qty_speech and "2ක්" not in qty_speech
    assert "950 යි" in qty_speech

    with TestClient(app) as client:
        assert "tablesOverlay" in client.get("/").text
        # Reset tables 1..8 free, then occupy Table 1 and Table 2
        for t in range(1, 9):
            client.post(f"/api/tables/{t}/occupancy", json={"occupied": False})
        client.post("/api/tables/1/occupancy", json={"occupied": True})
        client.post("/api/tables/2/occupancy", json={"occupied": True})

        # 1. Guest asks which tables are free -> triggers SHOW_TABLES overlay on robot face display
        r_free = client.post("/api/voice_audio", data={"text_hint": "ෆ්‍රී මේස මොනවද?", "surface": "robot_head"}).json()
        assert r_free["intent"] == "CHECK_FREE_TABLES"
        assert r_free["ui_action"] == "SHOW_TABLES"
        assert r_free["set_table"] == 3
        assert 1 not in r_free["table_availability"]["free_tables"]
        assert 3 in r_free["table_availability"]["free_tables"]
        assert "නිදහස්ව" in r_free["reply"]

        # 2. Guest asks specifically if occupied Table 1 is free
        r_t1 = client.post("/api/voice_audio", data={"text_hint": "මේස 1 ෆ්‍රී ද?", "surface": "robot_head"}).json()
        assert r_t1["intent"] == "CHECK_FREE_TABLES"
        assert r_t1["ui_action"] == "SHOW_TABLES"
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
    robot.reset_to_idle()
    robot.latest_detections = []
    with TestClient(app) as client:
        seq_before = int(client.get("/api/status").json()["speech"]["seq"])

        # 1. Google STT variation "මෙනූ එක" -> opens categorized menu + narration without bumping telemetry speech.seq
        r_menu = client.post("/api/voice_audio", data={"text_hint": "මෙනූ එක", "surface": "robot_head"}).json()
        assert r_menu["intent"] == "OPEN_MENU"
        assert r_menu["ui_action"] == "OPEN_MENU_AND_NARRATE"
        assert len(r_menu["menu_narration"]) == 9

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
            assert res["ui_action"] == "SHOW_CUSTOMER_ORDER"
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


def test_sentence_queue_word_sync_barge_in_and_full_autonomy(tmp_path: Path):
    """Verify SentenceSpeechQueue (queue.Queue + worker thread), word-synced segments, Barge-In stop, and 100% Autonomous loop."""
    import time as _time
    from voice.voice_assistant import speech_queue

    robot.orders = OrderManager(db_path=tmp_path / "autonomy_orders.json")
    robot.reset_to_idle()
    robot.set_autonomous_mode(True, auto_kitchen_prep_sec=0.3)

    with TestClient(app) as client:
        # 1. Normal <=320-char reply synthesizes as a single smooth continuous studio segment (zero <audio> src-swap clipping),
        #    while >320-char multi-sentence paragraphs split across SentenceSpeechQueue worker segments!
        r_add = client.post(
            "/api/voice_audio",
            data={"text_hint": "චිකන් කොත්තු දෙකක්", "surface": "robot_head", "table_id": "4"},
        ).json()
        assert r_add["intent"] == "ADD_TO_CART"
        segs = r_add.get("speech_segments") or []
        assert len(segs) == 1
        assert all(isinstance(s["words"], list) and len(s["words"]) > 0 and s["audio_b64"] for s in segs)

        long_para = (
            "ආයුබෝවන් මහත්මයා, සිරිදේවි හෝටලයේ විශේෂ ආහාර මෙනුව වෙත ඔබව ඉතාමත් ගෞරවයෙන් සහ ආදරයෙන් පිළිගන්නවා. "
            "අප සතුව උණුසුම් චිකන් කොත්තු, චීස් කොත්තු, සීෆුඩ් ෆ්‍රයිඩ් රයිස්, බිරියානි සහ ගමේ රසට පිසූ බත් සහ ව්‍යංජන වර්ග රාශියක් තිබෙනවා. "
            "ඊට අමතරව උණුසුම් කිරි තේ, ෆලූඩා, පළතුරු බීම සහ රසවත් අතුරුපස වර්ගත් දැන්ම ලබාගන්න පුළුවන්. "
            "ඔබට කැමති ඕනෑම ආහාරයක් සහ බීම වර්ගයක් දැන් කටහඬින්ම ඇණවුම් කළ හැකි අතර මම එය මේසය වෙතම රැගෙන එන්නම්."
        )
        assert len(long_para) > 340
        long_segs, _, _, _ = speech_queue.synthesize_sentences(long_para, lang="si")
        assert len(long_segs) >= 2
        assert all(isinstance(s["words"], list) and len(s["words"]) > 0 and s["audio_b64"] for s in long_segs)

        # 2. Barge-In endpoint clears TTS sentence queue and increments generation ID
        b1 = client.post("/api/voice_barge_in").json()
        b2 = client.post("/api/voice_barge_in").json()
        assert b1["ok"] is True and b2["generation"] > b1["generation"]

        # 3. Full Autonomous Self-Control: place order for Table 4 while robot is parked away at Table 2!
        robot.reset_to_idle()
        robot.current_station_id = 2  # Robot is currently away from Kitchen (ID 0)
        order = robot.orders.create_order(
            table_id=4,
            items=[{"id": "chicken_kottu", "qty": 1}],
            source="voice_ai",
            mark_ready=False,
        )
        t0 = float(order["created_mono"])

        # At t0 + 0.5s (>= auto_kitchen_prep_sec=0.3), step_control_once autonomously marks order READY_FOR_ROBOT
        # AND because robot is at station 2 (not Kitchen 0), autonomously dispatches robot to Kitchen (ID 0) first!
        robot.step_control_once(now=t0 + 0.5)
        assert robot.state == RobotState.RETURNING_HOME
        assert robot.target_id == 0

        # Robot arrives at Kitchen (Marker ID 0) -> autonomously picks up Order and dispatches to Table 4!
        robot.process_bgr_frame(_synthetic_marker_frame(marker_id=0, marker_px=260))
        robot.step_control_once()
        assert robot.current_station_id == 0
        assert robot.state == RobotState.NAVIGATING_TO_TABLE
        assert robot.target_id == 4

        # 4. Voice commands toggle Full Autonomy OFF and back ON
        r_off = client.post("/api/voice_audio", data={"text_hint": "මැනුවල් දාන්න", "surface": "robot_head"}).json()
        assert r_off["intent"] == "AUTONOMY_CONTROL"
        assert r_off["autonomous_mode"] is False

        r_on = client.post("/api/voice_audio", data={"text_hint": "ස්වයං පාලනය සක්‍රීය කරන්න", "surface": "robot_head"}).json()
        assert r_on["intent"] == "AUTONOMY_CONTROL"
        assert r_on["autonomous_mode"] is True

    robot.set_autonomous_mode(True, auto_kitchen_prep_sec=15.0)
    robot.reset_to_idle()


def test_unrestricted_open_domain_conversation_and_customer_gaze_turning():
    """Verify unrestricted free conversation on ANY topic (math, time, jokes, general knowledge, multi-turn) & customer gaze chassis turning."""
    robot.reset_to_idle()
    robot.chat_history.clear()

    with TestClient(app) as client:
        # 1. Math & symbolic expressions ("25 වැඩි කිරීම 8 කීයද?" & "2+2") must solve math, NEVER hijack into GOTO_TABLE
        r_math = client.post("/api/voice_audio", data={"text_hint": "25 වැඩි කිරීම 8 කීයද?", "surface": "robot_head"}).json()
        assert r_math["intent"] == "CHAT"
        assert "200" in r_math["reply"]

        r_sym = client.post("/api/voice_audio", data={"text_hint": "2+2", "surface": "robot_head"}).json()
        assert r_sym["intent"] == "CHAT"
        assert "4" in r_sym["reply"]
        assert robot.state == RobotState.IDLE

        # 2. General knowledge (Sri Lanka, Solar System) & live time
        r_sl = client.post("/api/voice_audio", data={"text_hint": "ශ්‍රී ලංකාව ගැන කියන්න", "surface": "robot_head"}).json()
        assert r_sl["intent"] == "CHAT"
        assert "ශ්‍රී ලංකාව" in r_sl["reply"]
        assert "ආහාර බැලීමට මෙනු එක කියන්න" not in r_sl["reply"]

        r_space = client.post("/api/voice_audio", data={"text_hint": "සූර්යග්‍රහ මණ්ඩලය ගැන කියන්න", "surface": "robot_head"}).json()
        assert r_space["intent"] == "CHAT"
        assert "බ්‍රහස්පති" in r_space["reply"]

        r_time = client.post("/api/voice_audio", data={"text_hint": "දැන් වෙලාව කීයද?", "surface": "robot_head"}).json()
        assert r_time["intent"] == "CHAT"
        assert "වේලාව" in r_time["reply"]

        # 3. Jokes + multi-turn follow-up ("තව එකක් කියන්න") using chat_history
        r_j1 = client.post("/api/voice_audio", data={"text_hint": "මට විහිළුවක් කියන්න", "surface": "robot_head"}).json()
        r_j2 = client.post("/api/voice_audio", data={"text_hint": "තව එකක් කියන්න", "surface": "robot_head"}).json()
        assert r_j1["intent"] == "CHAT" and r_j2["intent"] == "CHAT"
        assert r_j1["reply"] != r_j2["reply"]

        # 4. Arbitrary open-ended life/philosophy discussion NEVER hits canned menu refusal, and casual "ස්තූතියි" while IDLE stays IDLE
        r_open = client.post("/api/voice_audio", data={"text_hint": "අනාගත ලෝකයේ අභ්‍යවකාශ ගමන් කොහොම වෙයිද", "surface": "robot_head"}).json()
        assert r_open["intent"] == "CHAT"
        assert "ආහාර බැලීමට මෙනු එක කියන්න" not in r_open["reply"]

        r_thx = client.post("/api/voice_audio", data={"text_hint": "ස්තූතියි", "surface": "robot_head"}).json()
        assert r_thx["intent"] == "CHAT"
        assert robot.state == RobotState.IDLE

        # 5. Real-Time Customer Gaze Tracking: customer stands on left (guest_x = -0.65) -> chassis pivots left toward customer, then stops when centered!
        client.post("/api/sensors", json={"guest_present": True, "guest_x": -0.65, "guest_y": 0.05})
        robot.step_control_once()
        assert robot.guest_detected is True
        assert robot.motors.left_speed < robot.motors.right_speed  # Turning left toward customer

        client.post("/api/sensors", json={"guest_present": True, "guest_x": 0.0, "guest_y": 0.0})
        robot.step_control_once()
        assert robot.motors.left_speed == 0.0 and robot.motors.right_speed == 0.0


def test_phone_voice_to_pi_brain_to_esp32_wifi_motor_execution():
    """Verify full Phone UI Voice -> Raspberry Pi Brain -> ESP32 Wi-Fi UDP motor execution & 3-zone ultrasonic safety."""
    import socket as _socket

    # Spin up a real local UDP socket mimicking robot_siri_esp32.ino on the same Wi-Fi network
    udp_rx = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    udp_rx.bind(("127.0.0.1", 0))
    udp_rx.settimeout(0.5)
    mock_esp_port = udp_rx.getsockname()[1]

    prev_ip = robot.motors.esp32.esp32_ip
    prev_port = robot.motors.esp32.udp_port
    prev_proto = robot.motors.esp32.proto_version

    def _drain_udp() -> list[str]:
        pkts: list[str] = []
        while True:
            try:
                data, _ = udp_rx.recvfrom(256)
                pkts.append(data.decode("ascii", errors="ignore"))
            except Exception:
                break
        return pkts

    try:
        robot.motors.esp32.udp_port = mock_esp_port
        robot.motors.esp32.proto_version = 1
        robot.motors.set_esp32_ip("127.0.0.1", mark_seen=True)
        robot.reset_to_idle()
        _drain_udp()

        with TestClient(app) as client:
            # 1. Phone Voice Command: "ඉදිරියට යන්න" -> Pi Brain parses STEP_MOVE forward -> ESP32 receives "forward:<spd>"!
            r_fwd = client.post(
                "/api/voice_audio",
                data={"text_hint": "ඉදිරියට යන්න", "surface": "robot_head"},
            ).json()
            assert r_fwd["intent"] == "STEP_MOVE"
            pkts_fwd = _drain_udp()
            assert any(p.startswith("forward:") for p in pkts_fwd), f"Expected forward:<spd>, got {pkts_fwd}"

            # 2. Phone Voice Command: "වමට හැරෙන්න" -> ESP32 receives "left:<spd>"
            r_left = client.post(
                "/api/voice_audio",
                data={"text_hint": "වමට හැරෙන්න", "surface": "robot_head"},
            ).json()
            assert r_left["intent"] == "STEP_MOVE"
            pkts_left = _drain_udp()
            assert any(p.startswith("left:") for p in pkts_left), f"Expected left:<spd>, got {pkts_left}"

            # 3. Phone Voice Command: "දකුණු පැත්තට හැරෙන්න" -> ESP32 receives "right:<spd>"
            r_right = client.post(
                "/api/voice_audio",
                data={"text_hint": "දකුණු පැත්තට හැරෙන්න", "surface": "robot_head"},
            ).json()
            assert r_right["intent"] == "STEP_MOVE"
            pkts_right = _drain_udp()
            assert any(p.startswith("right:") for p in pkts_right), f"Expected right:<spd>, got {pkts_right}"

            # 4. Phone Voice Command: "දිගටම ඉදිරියට යන්න" -> continuous forward, then ESP32 posts 20cm obstacle -> auto-stops ESP32!
            r_cont = client.post(
                "/api/voice_audio",
                data={"text_hint": "දිගටම ඉදිරියට යන්න", "surface": "robot_head"},
            ).json()
            assert r_cont["intent"] == "STEP_MOVE"
            assert any(p.startswith("forward:") for p in _drain_udp())

            client.post(
                "/api/nav/sensor",
                json={"esp32": True, "center_cm": 18, "left_cm": 90, "right_cm": 120},
            )
            robot.step_control_once()
            pkts_obs_stop = _drain_udp()
            assert any(p == "stop:0" for p in pkts_obs_stop), f"Expected emergency stop:0, got {pkts_obs_stop}"
            assert robot.motors.left_speed == 0.0 and robot.motors.right_speed == 0.0

            # Clear obstacle and testProtocol v2 differential wheel PWM ("diff:<l_pwm>:<r_pwm>")
            client.post(
                "/api/nav/sensor",
                json={"esp32": True, "proto": 2, "center_cm": 180, "left_cm": 180, "right_cm": 180},
            )
            assert robot.motors.esp32.proto_version == 2
            client.post("/api/voice_audio", data={"text_hint": "පස්සට යන්න", "surface": "robot_head"})
            pkts_v2 = _drain_udp()
            assert any(p.startswith("diff:-") for p in pkts_v2), f"Expected diff:-pwm:-pwm, got {pkts_v2}"

            # 5. Phone Voice Command: "නවතින්න" -> triple burst "stop:0" / "brake:0" sent immediately to ESP32!
            r_stop = client.post(
                "/api/voice_audio",
                data={"text_hint": "නවතින්න", "surface": "robot_head"},
            ).json()
            assert r_stop["intent"] == "EMERGENCY_STOP"
            pkts_stop = _drain_udp()
            assert any(p in ("stop:0", "brake:0") for p in pkts_stop), f"Expected stop/brake packet, got {pkts_stop}"

            st_esp = client.get("/api/esp32/status").json()
            assert st_esp["ok"] is True and st_esp["commands_sent"] >= 5
    finally:
        robot.reset_to_idle()
        robot.motors.esp32.proto_version = prev_proto
        robot.motors.esp32.udp_port = prev_port
        robot.motors.set_esp32_ip(prev_ip, mark_seen=False)
        udp_rx.close()


def test_fullscreen_face_admin_page_categorized_menu_and_camera_obstacle_stop(tmp_path: Path):
    """Verify:
      1. '/' renders pure Full-Screen Robot Siri face without admin D-pad/settings clutter, while '/admin' serves Admin Control Center.
      2. Asking for the menu returns all 9 Sinhala categories with spoken narration strings & prefetch-safe /api/tts_segment audio.
      3. Customer voice ordering + 'ඕඩර් එක යවන්න' dispatches order to BOTH Admin and Kitchen (/api/orders).
      4. Camera 3-zone visual obstacle detection stops ESP32 forward motion without ultrasonic trigger.
    """
    import json as _json
    import numpy as _np

    robot.orders = OrderManager(db_path=tmp_path / "admin_kitchen_orders.json")
    robot.reset_to_idle()

    with TestClient(app) as client:
        # 1. Full-screen face vs dedicated Admin page separation
        face_html = client.get("/").text
        admin_html = client.get("/admin").text
        kitchen_html = client.get("/kitchen").text
        assert "siri-fullscreen-stage" in face_html
        assert "EMERGENCY STOP" not in face_html
        assert "Save ESP32" not in face_html
        assert "EMERGENCY STOP" in admin_html and "Save ESP32" in admin_html
        assert "wifiSsidInput" in admin_html
        assert "/admin" in kitchen_html

        wifi_st = client.get("/api/wifi/status").json()
        wifi_sc = client.get("/api/wifi/scan").json()
        assert wifi_st["ok"] is True and "mdns_url" in wifi_st
        assert wifi_sc["ok"] is True and isinstance(wifi_sc["networks"], list)

        # 2. Categorized menu + full spoken narration
        menu_res = client.get("/api/menu").json()
        assert menu_res["count"] == 56
        assert len(menu_res["categories"]) == 9
        assert sum(c["count"] for c in menu_res["categories"]) == 56

        r_open = client.post("/api/voice_audio", data={"text_hint": "මෙනු එක පෙන්නන්න", "surface": "robot_head"}).json()
        assert r_open["ui_action"] == "OPEN_MENU_AND_NARRATE"
        assert len(r_open["menu_narration"]) == 9
        first_narration = r_open["menu_narration"][0]["narration_si"]
        assert "කාණ්ඩයේ" in first_narration and "රුපියල්" in first_narration

        seg_res = client.post("/api/tts_segment", json={"text": first_narration}).json()
        assert seg_res["ok"] is True and len(seg_res["audio_b64"]) > 100

        # 3. Customer voice order -> visible cart -> command to send order to Admin & Kitchen
        r_item = client.post(
            "/api/voice_audio",
            data={"text_hint": "මේස 3ට චිකන් කොත්තු දෙකයි කිරි තේ එකයි", "surface": "robot_head", "table_id": "3"},
        ).json()
        assert r_item["intent"] == "ADD_TO_CART"
        assert r_item["ui_action"] == "SHOW_CUSTOMER_ORDER"
        cart_payload = _json.dumps(r_item["cart_add"])

        r_send = client.post(
            "/api/voice_audio",
            data={
                "text_hint": "ඕඩර් එක යවන්න",
                "surface": "robot_head",
                "table_id": "3",
                "cart": cart_payload,
            },
        ).json()
        assert r_send["intent"] in ("PLACE_ORDER", "PLACE_ORDER_DIRECT")
        assert r_send["ui_action"] == "ORDER_SENT_TO_ADMIN_AND_KITCHEN"
        ord_created = r_send["order"]
        assert ord_created["table_id"] == 3
        assert ord_created["sent_to"] == ["ADMIN", "KITCHEN"]
        assert ord_created["admin_received"] is True and ord_created["kitchen_received"] is True

        live_orders = client.get("/api/orders?active_only=true").json()["orders"]
        assert any(o["order_id"] == ord_created["order_id"] for o in live_orders)

        # 4. Camera 3-zone visual obstacle ahead stops forward drive even when ultrasonic reads 180cm clear!
        robot.ultrasonic.ingest_esp32_distances(center_cm=180, left_cm=180, right_cm=180)
        robot.manual_drive("forward_continuous", 0.55)
        assert robot.motors.left_speed > 0.1 and robot.motors.right_speed > 0.1

        # Create synthetic camera frame with dense high-contrast visual obstacle filling center floor corridor
        obs_frame = _np.full((360, 480, 3), 210, dtype=_np.uint8)
        for y in range(180, 355, 8):
            for x in range(135, 345, 8):
                color = (15, 20, 25) if ((x + y) // 8) % 2 == 0 else (245, 240, 235)
                obs_frame[y:y + 8, x:x + 8] = color
        robot.process_bgr_frame(obs_frame, is_simulated=False)
        assert robot.latest_scene_info["visual_obstacle_ahead"] is True
        robot.step_control_once()
        assert robot.motors.left_speed == 0.0 and robot.motors.right_speed == 0.0


def test_admin_teaching_mode_menu_crud_photo_upload_and_pure_pronunciation(tmp_path: Path):
    """Verify:
      1. Admin Robot Teaching Mode (/api/admin/teachings/*): custom Q&A trigger -> exact taught answer (TAUGHT_RULE), welcome speech, and motor route record/replay.
      2. Admin Menu Manager (/api/admin/menu/*): photo upload + editing item name/photo/price updates live /api/menu and voice ASK_PRICE immediately.
      3. Pure exact-word Sinhala speech formatter strips parenthetical English/symbols so ONLY exact Sinhala words are pronounced.
    """
    import time as _time
    from core.teaching_manager import RobotTeachingManager
    from voice.voice_assistant import format_clear_polite_speech

    prev_orders = robot.orders
    prev_teachings = robot.teachings
    uploaded_disk_path: Path | None = None

    try:
        robot.orders = OrderManager(
            db_path=tmp_path / "isolated_orders.json",
            menu_file=tmp_path / "isolated_menu.json",
        )
        robot.teachings = RobotTeachingManager(db_path=tmp_path / "isolated_teachings.json")
        robot.reset_to_idle()

        # Pure word pronunciation sanitizer check: strips English brackets, emojis, symbols
        clean_speech = format_clear_polite_speech("ආයුබෝවන්! 🌟 චිකන් කොත්තු (Chicken Kottu) රු. 1150/=")
        assert "Chicken" not in clean_speech
        assert "(" not in clean_speech and "/" not in clean_speech
        assert "රුපියල් 1150" in clean_speech

        with TestClient(app) as client:
            # 1. Admin page contains Teaching Mode & Menu Manager tabs, while Customer Face has Wake Overlay + Robot Eyes Corner
            face_html = client.get("/").text
            admin_html = client.get("/admin").text
            assert "robotEyesCorner" in face_html and "wakeOverlay" in face_html
            assert "tabPanelTeach" in admin_html and "tabPanelMenu" in admin_html

            # 2. Teach a custom Q&A rule in Admin Teaching Mode -> customer asks it -> exact taught answer!
            r_qa = client.post(
                "/api/admin/teachings/qa",
                json={
                    "trigger": "විශේෂ වට්ටම මොකක්ද",
                    "answer_si": "අද සියලුම කොත්තු සඳහා සියයට දහයක විශේෂ වට්ටමක් ලබා දෙනවා.",
                    "action": "NONE",
                },
            ).json()
            assert r_qa["ok"] is True

            r_ask = client.post(
                "/api/voice_audio",
                data={"text_hint": "අද විශේෂ වට්ටම මොකක්ද?", "surface": "robot_head"},
            ).json()
            assert r_ask["intent"] == "TAUGHT_RULE"
            assert "සියයට දහයක විශේෂ වට්ටමක්" in r_ask["reply"]

            # Custom welcome speech
            r_wel = client.post(
                "/api/admin/teachings/welcome",
                json={"welcome_si": "ආයුබෝවන්! සිරිදේවි හෝටලයට ඔබව සාදරයෙන් පිළිගනිමු."},
            ).json()
            assert r_wel["ok"] is True
            r_wel_live = client.get("/api/voice_welcome").json()
            assert "සිරිදේවි හෝටලයට ඔබව සාදරයෙන් පිළිගනිමු" in r_wel_live["reply"]

            # Record & replay a taught motor route to Table 2
            r_route = client.post(
                "/api/admin/teachings/route",
                json={
                    "station_id": 2,
                    "name_si": "මේස අංක 2",
                    "steps": [
                        {"direction": "forward", "speed": 0.45, "duration_sec": 0.12},
                        {"direction": "stop", "speed": 0.0, "duration_sec": 0.05},
                    ],
                },
            ).json()
            assert r_route["ok"] is True
            r_rep = client.post("/api/admin/teachings/route/2/replay").json()
            assert r_rep["ok"] is True
            _time.sleep(0.25)

            # 3. Admin Menu Photo Upload + Add/Edit Food Name, Photo & Price
            synth_img = np.full((240, 320, 3), (40, 140, 240), dtype=np.uint8)
            _, jpg_buf = cv2.imencode(".jpg", synth_img)
            r_photo = client.post(
                "/api/admin/menu/photo",
                files={"photo": ("test_special_biryani.jpg", jpg_buf.tobytes(), "image/jpeg")},
            ).json()
            assert r_photo["ok"] is True and r_photo["photo_url"].startswith("/static/foods/")
            uploaded_disk_path = Path(__file__).resolve().parent.parent / r_photo["photo_url"].lstrip("/")
            assert uploaded_disk_path.is_file()

            # Update Chicken Kottu price & photo + add brand new dish
            r_upd = client.post(
                "/api/admin/menu/item",
                json={
                    "id": "chicken_kottu",
                    "name_si": "සිරිදේවි ස්පෙෂල් චිකන් කොත්තු",
                    "name_en": "Siridevi Special Chicken Kottu",
                    "price_lkr": 1390,
                    "category": "Kottu",
                    "photo": r_photo["photo_url"],
                    "available": True,
                },
            ).json()
            assert r_upd["ok"] is True and r_upd["item"]["price_lkr"] == 1390

            r_new = client.post(
                "/api/admin/menu/item",
                json={
                    "name_si": "රෝයල් මට්න් බිරියානි",
                    "name_en": "Royal Mutton Biryani",
                    "price_lkr": 2250,
                    "category": "Rice & Curry",
                    "photo": r_photo["photo_url"],
                    "available": True,
                },
            ).json()
            assert r_new["ok"] is True and r_new["count"] == 57

            # Verify live menu and Robot Siri voice price inquiry reflect new Admin price immediately!
            live_menu = client.get("/api/menu").json()
            assert live_menu["count"] == 57
            kottu_entry = next(i for i in live_menu["menu"] if i["id"] == "chicken_kottu")
            assert kottu_entry["price_lkr"] == 1390 and kottu_entry["photo"] == r_photo["photo_url"]

            r_price = client.post(
                "/api/voice_audio",
                data={"text_hint": "චිකන් කොත්තු මිල කීයද?", "surface": "robot_head"},
            ).json()
            assert "1390" in r_price["reply"]

            r_del = client.delete(f"/api/admin/menu/item/{r_new['item']['id']}").json()
            assert r_del["ok"] is True and r_del["count"] == 56

            # 4. Verify HD face pupils/brows/mouth-bars AND active AQ. Gemini Voice Key path (zero NameError, zero crash!)
            assert "leftPupil" in face_html and "foreheadCore" in face_html and "mouth-bar" in face_html
            import os as _os
            prev_env_key = _os.environ.get("GEMINI_API_KEY")
            try:
                _os.environ["GEMINI_API_KEY"] = "AQ.Ab8RN_pi_active_key_regression_test"
                r_aq_wel = client.post("/api/voice_welcome").json()
                assert r_aq_wel["ok"] is True and len(r_aq_wel["reply"]) > 5
                r_aq_qa = client.post(
                    "/api/voice_audio",
                    data={"text_hint": "ඔයාගේ නම මොකක්ද?", "surface": "robot_head"},
                ).json()
                assert r_aq_qa["ok"] is True and "සිරි" in r_aq_qa["reply"]
            finally:
                if prev_env_key is None:
                    _os.environ.pop("GEMINI_API_KEY", None)
                else:
                    _os.environ["GEMINI_API_KEY"] = prev_env_key

            # 5. Live Camera Customer Vision Q&A + Multi-Turn Waiter Dialogue ("චිකන් කොත්තු තියෙනවද?" -> "හරි දෙකක් දාන්න")
            assert "eyesBoxCanvas" in face_html
            with robot._lock:
                robot._last_real_frame_ts = _time.monotonic()
                robot._last_guest_seen_ts = _time.monotonic()
                robot.guest_detected = True
                robot.guest_count = 2
                robot.guest_x_norm = 0.0
                robot.guest_shirt_color_si = "නිල්"

            r_see = client.post(
                "/api/voice_audio",
                data={"text_hint": "මාව පේනවද?", "surface": "robot_head"},
            ).json()
            assert "කැමරා ඇස්වලින්" in r_see["reply"] and "නිල්" in r_see["reply"]

            r_q_food = client.post(
                "/api/voice_audio",
                data={"text_hint": "චිකන් කොත්තු තියෙනවද?", "surface": "robot_head"},
            ).json()
            assert r_q_food["intent"] == "ASK_FOOD_INFO"
            assert not r_q_food["cart_add"]

            r_follow = client.post(
                "/api/voice_audio",
                data={"text_hint": "හරි දෙකක් දාන්න", "surface": "robot_head"},
            ).json()
            assert r_follow["intent"] == "ADD_TO_CART"
            assert r_follow["cart_add"][0]["id"] == "chicken_kottu"
            assert r_follow["cart_add"][0]["qty"] == 2
    finally:
        if uploaded_disk_path and uploaded_disk_path.exists():
            uploaded_disk_path.unlink(missing_ok=True)
        robot.orders = prev_orders
        robot.teachings = prev_teachings
        robot.reset_to_idle()


def test_autonomous_menu_order_decisions_path_cruise_bypass_and_diagnostics(tmp_path: Path):
    """Verify:
      1. /api/diagnostics reports live subsystems, and '/' renders visible camera vision lens + dual voice/touch movement controls without rigid example prompts.
      2. Autonomous menu & order decision engine selects dishes within spoken budget & dietary preferences (e.g. 3 guests within Rs. 3000, mild kids dish) without scripted '... කියා පවසන්න' tutorials.
      3. Voice & button 'path_cruise' follows walkable floor path_center_x AND actively steers around obstacles (PATH_BYPASS_TURN -> PATH_BYPASS_PASS -> PATH_CRUISING) instead of stopping dead.
    """
    prev_orders = robot.orders
    try:
        robot.orders = OrderManager(db_path=tmp_path / "autonomy_decision_orders.json")
        robot.reset_to_idle()

        with TestClient(app) as client:
            # 1. Diagnostics & unscripted UI check
            diag = client.get("/api/diagnostics").json()
            assert diag["ok"] is True
            assert diag["menu_count"] == 56
            assert isinstance(diag["path_center_x"], float)

            face_html = client.get("/").text
            assert "motionPadFab" in face_html and "motionControlDrawer" in face_html
            assert "pathCruiseTouchBtn" in face_html and "robot-eyes-lens" in face_html
            assert "උදා:" not in face_html and "කියා පවසන්න" not in face_html

            # 2. Autonomous culinary & order decision-making (party of 3 within Rs. 3000 budget)
            r_budget = client.post(
                "/api/voice_audio",
                data={
                    "text_hint": "අපි තුන් දෙනෙකුට රුපියල් 3000කට ඇතිවෙන්න ඔයාම හොඳ කෑමක් තෝරලා දාන්න",
                    "surface": "robot_head",
                    "table_id": "2",
                },
            ).json()
            assert r_budget["ok"] is True
            assert r_budget["intent"] == "ADD_TO_CART"
            assert len(r_budget["cart_add"]) >= 1
            menu_prices = {m["id"]: m["price_lkr"] for m in client.get("/api/menu").json()["menu"]}
            chosen_total = sum(menu_prices[c["id"]] * c["qty"] for c in r_budget["cart_add"])
            assert 0 < chosen_total <= 3000, f"Expected autonomous cart <= 3000 LKR, got {chosen_total}"
            assert "කියා පවසන්න" not in r_budget["reply"]

            # Autonomous mild / kid-friendly choice
            r_kids = client.post(
                "/api/voice_audio",
                data={
                    "text_hint": "සැර අඩු පොඩි ළමයෙකුට හොඳ කෑමක් ඔයාම තෝරලා දාන්න",
                    "surface": "robot_head",
                    "table_id": "2",
                },
            ).json()
            assert r_kids["intent"] == "ADD_TO_CART"
            assert len(r_kids["cart_add"]) >= 1
            assert r_kids["order_note"] == "සැර අඩුවෙන්"
            assert "කියා පවසන්න" not in r_kids["reply"]

            # 3. Dual voice + button Path Cruise & Active Obstacle Bypass
            # Clear floor frame with walkable path slightly to the right
            clear_frame = np.full((360, 480, 3), 210, dtype=np.uint8)
            robot.process_bgr_frame(clear_frame, is_simulated=False)
            robot.ultrasonic.ingest_esp32_distances(center_cm=175, left_cm=160, right_cm=170)

            r_vcruise = client.post(
                "/api/voice_audio",
                data={"text_hint": "පාර දිගේ යන්න", "surface": "robot_head"},
            ).json()
            assert r_vcruise["intent"] == "STEP_MOVE"
            robot.step_control_once()
            assert robot.latest_nav_info["action"] == "PATH_CRUISING"
            assert robot.motors.left_speed > 0.15 and robot.motors.right_speed > 0.15

            # Button trigger for path_cruise + obstacle ahead (center=18cm, left=38cm, right=155cm -> active RIGHT bypass turn!)
            r_bcruise = client.post("/api/manual", json={"direction": "path_cruise", "speed": 0.50}).json()
            assert r_bcruise["ok"] is True
            robot.ultrasonic.ingest_esp32_distances(center_cm=18, left_cm=38, right_cm=155)
            robot.step_control_once()
            assert robot.latest_nav_info["action"] == "PATH_BYPASS_TURN"
            assert str(robot.latest_nav_info["bypass_dir"]).upper() == "RIGHT"
            assert robot.motors.left_speed > 0 and robot.motors.right_speed < 0
    finally:
        robot.orders = prev_orders
        robot.reset_to_idle()
