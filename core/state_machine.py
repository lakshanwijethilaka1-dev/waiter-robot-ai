"""Main Waiter Robot AI State Machine orchestrating Full Phone/Tablet Sensor Suite, ArUco Vision, Voice, Order Queue, and TB6612FNG Motors.

Leverages every built-in Phone/Tablet hardware capability:
  1. Display + Touch + WakeLock + Fullscreen (Animated Face, Table Confirmation, On-Screen Menu)
  2. Rear/Front Camera + Auto-Torch LED Flashlight (ArUco 3D Pose + Visual Floor Free-Space + Low-Light Trigger)
  3. 9-Axis IMU Gyroscope & Compass (Closed-loop turn angles + Anti-Spill Tray Tilt Protection)
  4. 3-Axis Accelerometer (Physical Bump / Collision Emergency Brake)
  5. Microphone + Web Audio Level Meter (Sinhala/English Voice Recognition)
  6. Speaker + Web Audio Chime Synthesizer (Sinhala gTTS + Offline Arrival/Warning Tones)
  7. Battery Telemetry (Live Head-Tablet Battery % & Charging state)
"""

from __future__ import annotations

from collections import deque
from enum import Enum
import logging
import threading
import time
from typing import Deque, Dict, List, Optional

import cv2
import numpy as np

from config import RobotConfig
from hardware.motors import TB6612MotorDriver
from hardware.ultrasonic import UltrasonicMonitor
from navigation.navigator import MarkerNavigator
from orders.order_manager import OrderManager
from vision.calibration import ChessboardCalibrator
from vision.detector import ArucoPoseDetector
from vision.floor_analyzer import analyze_scene_and_floor
from voice.voice_assistant import (
    LocalSpeakerTTS,
    answer_open_domain_fallback,
    format_sinhala_number_list,
    match_spoken_menu_items,
    parse_voice_command,
    speech_queue,
    synthesize_male_robot_voice,
    understand_voice_turn,
)

logger = logging.getLogger("waiter_robot.core")


class RobotState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    NAVIGATING_TO_TABLE = "NAVIGATING_TO_TABLE"
    WAITING_AT_TABLE = "WAITING_AT_TABLE"
    RETURNING_HOME = "RETURNING_HOME"
    OBSTACLE_PAUSED = "OBSTACLE_PAUSED"
    MANUAL_OVERRIDE = "MANUAL_OVERRIDE"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class WaiterRobotController:
    """Thread-safe robot brain fusing Phone/Tablet sensors, OpenCV ArUco, Order Queue, and TB6612FNG motors."""

    def __init__(self, cfg: Optional[RobotConfig] = None) -> None:
        self.cfg = cfg or RobotConfig.load()
        self._lock = threading.RLock()
        self._step_move_timer: Optional[threading.Timer] = None

        self.ultrasonic = UltrasonicMonitor(self.cfg.ultrasonic)
        self.motors = TB6612MotorDriver(
            self.cfg.tb6612,
            on_esp32_sensor=self._on_esp32_sensor,
            on_esp32_ip_learned=self._on_esp32_ip_learned,
        )
        self.detector = ArucoPoseDetector(self.cfg.vision)
        self.navigator = MarkerNavigator(self.cfg.navigation, self.motors, self.ultrasonic)
        self.calibrator = ChessboardCalibrator()
        self.orders = OrderManager()
        from core.teaching_manager import RobotTeachingManager

        self.teachings = RobotTeachingManager()
        self.local_tts = LocalSpeakerTTS()

        self.state: RobotState = RobotState.IDLE
        self._resume_nav_state: Optional[RobotState] = None
        self.target_id: Optional[int] = None
        self.active_order_id: Optional[int] = None
        self._table_wait_started: Optional[float] = None
        self._last_obstacle_announce: float = 0.0

        # 100% Autonomous Self-Control ("ස්වයං පාලනය") + Camera Path Cruise & Obstacle Bypass state
        self.autonomous_mode: bool = True
        self._path_cruise_active: bool = False
        self._cruise_bypass_phase: Optional[str] = None
        self._cruise_bypass_dir: str = "right"
        self._cruise_bypass_start: float = 0.0
        self._cruise_bypass_heading: Optional[float] = None
        self.auto_kitchen_prep_sec: float = 15.0
        self.auto_table_release_sec: float = 1800.0
        self.current_station_id: int = 0
        self.guest_detected: bool = False
        self.guest_count: int = 0
        self.guest_box: Optional[List[float]] = None
        self.guest_shirt_color_si: str = ""
        self.last_discussed_item: Optional[Dict[str, object]] = None
        self.guest_x_norm: float = 0.0  # -1.0 (left) .. 0.0 (center) .. +1.0 (right)
        self.guest_y_norm: float = 0.0  # -1.0 (up)   .. 0.0 (center) .. +1.0 (down)
        self._last_guest_seen_ts: float = 0.0
        self._orienting_to_guest: bool = False
        self._last_face_check_ts: float = 0.0
        self._last_guest_greet_ts: float = time.monotonic()
        self._last_low_batt_ts: float = 0.0
        self._face_cascade = None
        self._profile_cascade = None
        try:
            cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            fc = cv2.CascadeClassifier(cascade_path)
            if not fc.empty():
                self._face_cascade = fc
            prof_path = cv2.data.haarcascades + "haarcascade_profileface.xml"
            pc = cv2.CascadeClassifier(prof_path)
            if not pc.empty():
                self._profile_cascade = pc
        except Exception:
            self._face_cascade = None

        self.latest_detections: List[Dict[str, object]] = []
        self.latest_nav_info: Dict[str, object] = {}
        self.latest_scene_info: Dict[str, object] = {
            "brightness": 120.0,
            "low_light": False,
            "visual_free_bias": 0.0,
        }
        # Phone / Tablet onboard hardware sensor telemetry
        self.phone_sensors: Dict[str, object] = {
            "connected": False,
            "heading_deg": None,
            "pitch_deg": 0.0,
            "roll_deg": 0.0,
            "accel_g": 0.0,
            "battery_pct": None,
            "charging": None,
            "mic_level": 0.0,
            "torch_on": False,
            "recommend_torch": False,
            "wake_lock": False,
            "tilt_warning": False,
            "last_update_ts": 0.0,
        }

        self.latest_annotated_jpeg: Optional[bytes] = None
        self.latest_raw_bgr: Optional[np.ndarray] = None
        self.last_frame_ts: float = 0.0
        self._last_browser_frame_ts: float = 0.0
        self._last_real_frame_ts: float = 0.0
        self.active_camera_backend: str = "initializing"
        self._sim_zoom_px: float = 105.0
        self._sim_zoom_target: Optional[int] = None
        self.fps: float = 0.0

        self._speech_seq: int = 0
        self.last_speech: Dict[str, object] = {
            "seq": 0,
            "text_si": "ආයුබෝවන්! මම රොබෝ සිරි. ඕනෑම දෙයක් ගැන මා සමඟ නිදහසේ කතා කරන්න.",
            "text_en": "Ayubowan! I am Robot Siri. Feel free to talk with me about anything.",
            "tone": "ready",
        }
        self.chat_history: Deque[Dict[str, str]] = deque(maxlen=24)
        self.event_log: Deque[Dict[str, object]] = deque(maxlen=45)

        self._running = False
        self._control_thread: Optional[threading.Thread] = None
        self._capture_thread: Optional[threading.Thread] = None

        self._log_event("System initialized (100% Autonomous + Unrestricted Open-Domain Chat + Gaze Tracking).")

    def _log_event(self, message: str) -> None:
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "state": self.state.value,
            "message": message,
        }
        self.event_log.appendleft(entry)
        logger.info("[%s] %s", self.state.value, message)

    def announce(self, text_si: str, text_en: str, tone: str = "info") -> None:
        """Queue a bilingual speech + WebAudio chime event for the Phone/Tablet & Raspberry Pi speaker."""
        with self._lock:
            self._speech_seq += 1
            self.last_speech = {
                "seq": self._speech_seq,
                "text_si": text_si,
                "text_en": text_en,
                "tone": tone,  # "info" | "arrival" | "warn" | "error"
            }
            self._log_event(f"🔊 {text_si} ({text_en})")
        self.local_tts.speak_async(text_si or text_en)

    # ------------------------------------------------------------------
    # Phone / Tablet IMU, Accelerometer, Battery, Mic, Torch Ingestion
    # ------------------------------------------------------------------
    def ingest_phone_sensors(self, payload: Dict[str, object]) -> Dict[str, object]:
        """Fuse real-time IMU orientation, accelerometer bump, battery, customer gaze, and mic telemetry."""
        now = time.monotonic()
        with self._lock:
            heading = payload.get("heading_deg")
            pitch = float(payload.get("pitch_deg") or 0.0)
            roll = float(payload.get("roll_deg") or 0.0)
            accel_g = float(payload.get("accel_g") or 0.0)
            impact = bool(payload.get("impact") or accel_g >= 2.45)

            if heading is not None:
                self.navigator.imu_heading_deg = float(heading) % 360.0

            # Ingest 15-20 FPS client-side browser FaceDetector / Customer Tracker coordinates if present
            if payload.get("guest_present") is True and payload.get("guest_x") is not None:
                gx = max(-1.0, min(1.0, float(payload["guest_x"])))
                gy = max(-1.0, min(1.0, float(payload.get("guest_y") or 0.0)))
                was_fresh = self.guest_detected and (now - self._last_guest_seen_ts) <= 1.2
                self.guest_detected = True
                if abs(gx) < 0.08:
                    self.guest_x_norm = 0.0
                elif not was_fresh:
                    self.guest_x_norm = round(gx, 3)
                else:
                    self.guest_x_norm = round(0.30 * self.guest_x_norm + 0.70 * gx, 3)
                self.guest_y_norm = round(gy if not was_fresh else (0.30 * self.guest_y_norm + 0.70 * gy), 3)
                self._last_guest_seen_ts = now

            tilt_abs = abs(roll)
            tilt_warning = tilt_abs >= 14.0
            self.navigator.tray_tilt_slowdown = 0.5 if tilt_warning else 1.0

            batt_val = payload.get("battery_pct", self.phone_sensors.get("battery_pct"))
            chg_val = payload.get("charging", self.phone_sensors.get("charging"))

            self.phone_sensors.update(
                {
                    "connected": True,
                    "heading_deg": round(float(heading), 1) if heading is not None else None,
                    "pitch_deg": round(pitch, 1),
                    "roll_deg": round(roll, 1),
                    "accel_g": round(accel_g, 2),
                    "battery_pct": batt_val,
                    "charging": chg_val,
                    "mic_level": round(float(payload.get("mic_level") or 0.0), 2),
                    "torch_on": bool(payload.get("torch_on", self.phone_sensors.get("torch_on"))),
                    "wake_lock": bool(payload.get("wake_lock", self.phone_sensors.get("wake_lock"))),
                    "tilt_warning": tilt_warning,
                    "recommend_torch": bool(self.latest_scene_info.get("low_light", False)),
                    "last_update_ts": now,
                }
            )

            # Emergency collision brake if Phone/Tablet accelerometer detects a physical impact while moving
            if impact and self.state in (
                RobotState.NAVIGATING_TO_TABLE,
                RobotState.RETURNING_HOME,
                RobotState.MANUAL_OVERRIDE,
            ):
                self.motors.brake()
                self.target_id = None
                self.state = RobotState.EMERGENCY_STOP
                self.announce(
                    "ගැටීමක් හඳුනාගත්තා! ආරක්ෂාව සඳහා රොබෝවා නතර විය.",
                    "Impact detected by onboard accelerometer! Emergency brake engaged.",
                    tone="error",
                )
            elif (
                self.autonomous_mode
                and batt_val is not None
                and float(batt_val) <= 15.0
                and not bool(chg_val)
                and self.state == RobotState.IDLE
                and self.current_station_id != 0
                and (now - self._last_low_batt_ts) >= 60.0
            ):
                self._last_low_batt_ts = now
                self._log_event(f"🔋 Low battery ({batt_val}%) — autonomously returning to Kitchen base.")
                self.dispatch_to_destination(0)

            return {
                "ok": True,
                "recommend_torch": self.phone_sensors["recommend_torch"],
                "guest_x": self.guest_x_norm,
                "guest_y": self.guest_y_norm,
                "guest_detected": self.guest_detected,
                "state": self.state.value,
            }

    # ------------------------------------------------------------------
    # Camera frame ingestion (Phone/Tablet WebSocket OR IP Webcam / USB)
    # ------------------------------------------------------------------
    def ingest_jpeg_frame(self, jpeg_bytes: bytes) -> bool:
        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            return False
        now = time.monotonic()
        with self._lock:
            self._last_browser_frame_ts = now
            self.active_camera_backend = "phone_browser"
        self.process_bgr_frame(bgr, is_simulated=False)
        return True

    def process_bgr_frame(self, bgr: np.ndarray, is_simulated: bool = False) -> None:
        """Camera = Robot's Eyes: ArUco 3D pose + 3-Zone Visual Obstacle Radar + Live Customer Tracking -> Pi Brain -> ESP32."""
        from vision.floor_analyzer import annotate_vision_corridor

        now = time.monotonic()
        with self._lock:
            target = self.target_id
            auto_on = self.autonomous_mode
            cur_state = self.state
            cam_backend = self.active_camera_backend

        detections, annotated = self.detector.detect(bgr, target_id=target, annotate=True)
        scene = analyze_scene_and_floor(bgr, detections=detections)
        if not is_simulated:
            annotate_vision_corridor(annotated, scene)

        h, w = annotated.shape[:2]
        close_person_ahead = False

        # Real-Time Customer & Forward Person Eye Detection (~6 Hz in ALL states — sees customers, tracks gaze, greets, and avoids people!)
        if (
            not is_simulated
            and self._face_cascade is not None
            and (now - self._last_face_check_ts) >= 0.16
        ):
            self._last_face_check_ts = now
            try:
                small_w = 240
                small_h = max(120, int(h * (240.0 / max(1, w))))
                bgr_sm = cv2.resize(bgr, (small_w, small_h))
                gray_sm = cv2.equalizeHist(cv2.cvtColor(bgr_sm, cv2.COLOR_BGR2GRAY))
                faces = self._face_cascade.detectMultiScale(
                    gray_sm, scaleFactor=1.12, minNeighbors=3, minSize=(20, 20)
                )
                if len(faces) == 0 and self._profile_cascade is not None:
                    faces = self._profile_cascade.detectMultiScale(
                        gray_sm, scaleFactor=1.15, minNeighbors=3, minSize=(22, 22)
                    )
                if len(faces) > 0:
                    fx, fy, fw, fh = max(faces, key=lambda b: b[2] * b[3])
                    gx = ((fx + fw * 0.5) / float(small_w) - 0.5) * 2.0
                    gy = ((fy + fh * 0.5) / float(small_h) - 0.5) * 2.0
                    face_width_ratio = fw / float(small_w)
                    close_person_ahead = bool(face_width_ratio >= 0.30 and abs(gx) <= 0.55)

                    # Estimate customer shirt/clothing color below detected face for live visual conversation!
                    shirt_si = ""
                    ty0 = min(small_h - 4, int(fy + fh * 1.08))
                    ty1 = min(small_h, int(fy + fh * 1.85))
                    tx0 = max(0, int(fx - fw * 0.15))
                    tx1 = min(small_w, int(fx + fw * 1.15))
                    if ty1 - ty0 >= 6 and tx1 - tx0 >= 8:
                        patch = bgr_sm[ty0:ty1, tx0:tx1]
                        hsv_p = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                        mh, ms, mv = (
                            float(np.median(hsv_p[:, :, 0])),
                            float(np.median(hsv_p[:, :, 1])),
                            float(np.median(hsv_p[:, :, 2])),
                        )
                        if mv < 48:
                            shirt_si = "කළු"
                        elif ms < 34 and mv > 175:
                            shirt_si = "සුදු"
                        elif ms < 38:
                            shirt_si = "අළු"
                        elif mh < 11 or mh >= 166:
                            shirt_si = "රතු"
                        elif mh < 24:
                            shirt_si = "තැඹිලි"
                        elif mh < 36:
                            shirt_si = "කහ"
                        elif mh < 86:
                            shirt_si = "කොළ"
                        elif mh < 132:
                            shirt_si = "නිල්"
                        elif mh < 155:
                            shirt_si = "දම්"
                        else:
                            shirt_si = "රෝස"

                    sx = w / float(small_w)
                    sy = h / float(small_h)
                    bx0, by0, bx1, by1 = int(fx * sx), int(fy * sy), int((fx + fw) * sx), int((fy + fh) * sy)
                    box_col = (0, 140, 255) if close_person_ahead else (90, 255, 80)
                    cv2.rectangle(annotated, (bx0, by0), (bx1, by1), box_col, 2)
                    cv2.putText(
                        annotated,
                        f"CUSTOMER ({len(faces)})",
                        (bx0, max(46, by0 - 6)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.48,
                        box_col,
                        2,
                        cv2.LINE_AA,
                    )
                    with self._lock:
                        was_absent_sec = (now - self._last_guest_seen_ts) if self._last_guest_seen_ts > 0 else 999.0
                        self.guest_detected = True
                        self.guest_count = int(len(faces))
                        self.guest_box = [
                            round(fx / float(small_w), 3),
                            round(fy / float(small_h), 3),
                            round(fw / float(small_w), 3),
                            round(fh / float(small_h), 3),
                        ]
                        if shirt_si:
                            self.guest_shirt_color_si = shirt_si
                        self.guest_x_norm = round(0.30 * self.guest_x_norm + 0.70 * gx, 3)
                        self.guest_y_norm = round(0.30 * self.guest_y_norm + 0.70 * gy, 3)
                        self._last_guest_seen_ts = now
                    if (
                        auto_on
                        and cur_state == RobotState.IDLE
                        and was_absent_sec >= 6.0
                        and (now - self._last_guest_greet_ts) >= 35.0
                    ):
                        self._last_guest_greet_ts = now
                        avail = self.orders.get_table_availability()
                        rec = avail.get("recommended_table")
                        free_part = f" මේස අංක {rec} නිදහස්ව තිබෙනවා." if rec else ""
                        self.announce(
                            f"ආයුබෝවන්! සිරිදේවි හෝටලයට ඔබව සාදරයෙන් පිළිගන්නවා.{free_part} මම ඔබව දකිනවා, කැමති ඕනෑම දෙයක් ගැන මා සමඟ කෙලින්ම කතා කරන්න.",
                            "Ayubowan! Welcome to Siridevi Hotel.",
                            tone="info",
                        )
                else:
                    with self._lock:
                        if (now - self._last_guest_seen_ts) > 1.8:
                            self.guest_detected = False
                            self.guest_count = 0
                            self.guest_box = None
                            self.guest_x_norm = round(self.guest_x_norm * 0.65, 3)
                            self.guest_y_norm = round(self.guest_y_norm * 0.65, 3)
            except Exception:
                pass

        if close_person_ahead:
            scene["visual_obstacle_ahead"] = True
            scene["visual_clearance_cm"] = 25.0
            scene["person_ahead"] = True

        cv2.rectangle(annotated, (0, 0), (w, 34), (20, 24, 34), -1)
        banner = f"STATE: {self.state.value} | EYES: {cam_backend}"
        if auto_on:
            banner += " | AUTO"
        if target is not None:
            dest_name = self.cfg.destinations.get(target, {}).get("name_en", f"ID {target}")
            banner += f" | TARGET: {dest_name}"
        if scene.get("visual_obstacle_ahead") and not is_simulated:
            banner += " | OBSTACLE AHEAD!"
        elif scene["low_light"] and not is_simulated:
            banner += " | LOW-LIGHT (TORCH)"
        cv2.putText(
            annotated,
            banner,
            (10, 23),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (80, 180, 255) if not scene.get("visual_obstacle_ahead") else (80, 80, 255),
            1,
            cv2.LINE_AA,
        )

        ok, enc = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 75])

        with self._lock:
            if self.last_frame_ts > 0:
                dt = max(1e-3, now - self.last_frame_ts)
                inst_fps = 1.0 / dt
                self.fps = round(0.8 * self.fps + 0.2 * inst_fps, 1) if self.fps > 0 else round(inst_fps, 1)
            self.last_frame_ts = now
            if not is_simulated:
                self._last_real_frame_ts = now
            self.latest_raw_bgr = bgr
            self.latest_detections = detections
            self.latest_scene_info = scene
            self.navigator.visual_free_bias = float(scene["visual_free_bias"])
            self.navigator.visual_clearance_cm = (
                None if is_simulated else float(scene.get("visual_clearance_cm", 180.0))
            )
            if not is_simulated:
                self.phone_sensors["recommend_torch"] = bool(scene["low_light"])
            if ok:
                self.latest_annotated_jpeg = enc.tobytes()

    # ------------------------------------------------------------------
    # Commands, Order Queue Auto-Dispatch & Voice Dispatch
    # ------------------------------------------------------------------
    def set_listening(self, active: bool = True) -> None:
        with self._lock:
            if active and self.state == RobotState.IDLE:
                self.state = RobotState.LISTENING
                self._log_event("Listening for voice command...")
            elif not active and self.state == RobotState.LISTENING:
                self.state = RobotState.IDLE

    def dispatch_to_destination(
        self,
        marker_id: int,
        order_id: Optional[int] = None,
        announce: bool = True,
    ) -> Dict[str, object]:
        """Start autonomous navigation to a Table (ID 1..8), Bar (ID 9), or Kitchen (ID 0)."""
        with self._lock:
            if marker_id not in self.cfg.destinations:
                return {"ok": False, "error": f"Unknown destination ID {marker_id}"}

            dest = self.cfg.destinations[marker_id]
            self.target_id = marker_id
            self.active_order_id = order_id
            self._table_wait_started = None
            self.navigator.start_target()

            if marker_id == 0:
                self.state = RobotState.RETURNING_HOME
                if announce:
                    self.announce(
                        "මම දැන් නැවත මුළුතැන්ගෙය වෙත යනවා.",
                        "Returning to the kitchen.",
                        tone="info",
                    )
            else:
                self.state = RobotState.NAVIGATING_TO_TABLE
                if announce:
                    order_tag_si = f", ඇණවුම් අංක {order_id} රැගෙන" if order_id else ""
                    self.announce(
                        f"මම දැන් {dest['name_si']} වෙත{order_tag_si} පිටත් වෙනවා.",
                        f"Navigating to {dest['name_en']}.",
                        tone="info",
                    )
            return {
                "ok": True,
                "state": self.state.value,
                "target_id": marker_id,
                "order_id": order_id,
            }

    def set_autonomous_mode(
        self,
        enabled: bool,
        auto_kitchen_prep_sec: Optional[float] = None,
    ) -> Dict[str, object]:
        """Enable or pause 100% Autonomous Self-Control ('ස්වයං පාලනය')."""
        with self._lock:
            self.autonomous_mode = bool(enabled)
            if auto_kitchen_prep_sec is not None:
                self.auto_kitchen_prep_sec = max(0.0, float(auto_kitchen_prep_sec))
            if self.autonomous_mode and self.state in (RobotState.EMERGENCY_STOP, RobotState.MANUAL_OVERRIDE):
                self.motors.stop()
                self.target_id = None
                self.state = RobotState.IDLE
            self._log_event(
                f"🤖 ස්වයං පාලනය (Full Autonomy): {'ON' if self.autonomous_mode else 'OFF'} "
                f"(auto_prep={self.auto_kitchen_prep_sec}s)"
            )
            return {
                "ok": True,
                "autonomous_mode": self.autonomous_mode,
                "auto_kitchen_prep_sec": self.auto_kitchen_prep_sec,
                "state": self.state.value,
            }

    def try_dispatch_next_queued_order(self, announce: bool = True) -> Optional[Dict[str, object]]:
        """If robot is IDLE and autonomy/auto-dispatch is enabled, collect from Kitchen (ID 0) and deliver next READY_FOR_ROBOT order."""
        with self._lock:
            if self.state != RobotState.IDLE or not (self.cfg.auto_dispatch_ready_orders or self.autonomous_mode):
                return None
            if not self.orders.has_ready_orders():
                return None
            # If robot is away from Kitchen (ID 0), autonomously return to Kitchen first to pick up the food!
            if self.autonomous_mode and self.current_station_id != 0:
                self._log_event("🏠 Order ready at Kitchen — autonomously returning to Kitchen (ID 0) for pickup.")
                self.dispatch_to_destination(0, announce=announce)
                return None
            next_order = self.orders.pop_next_ready_order()
            if next_order is None:
                return None
            table_id = int(next_order["table_id"])
            order_id = int(next_order["order_id"])
            self._log_event(f"📦 Auto-dispatching queued Order #{order_id} -> Table {table_id}")
            self.dispatch_to_destination(table_id, order_id=order_id, announce=announce)
            return next_order

    def confirm_order_picked_up(self, announce: bool = True) -> Dict[str, object]:
        """Triggered at table when guest takes food (via tablet button or voice)."""
        with self._lock:
            if self.target_id in range(1, 9):
                self.orders.complete_delivering_for_table(self.target_id)
            self.active_order_id = None
            if announce:
                self.announce(
                    "බොහොම ස්තූතියි! ඔබට සුබ ආහාර වේලක් වේවා. මම දැන් නැවත මුළුතැන්ගෙය වෙත යනවා.",
                    "Thank you very much! Enjoy your meal. Returning to the kitchen.",
                    tone="info",
                )
            self.target_id = 0
            self._table_wait_started = None
            self.navigator.start_target()
            self.state = RobotState.RETURNING_HOME
            return {"ok": True, "state": self.state.value, "target_id": 0}

    def _on_esp32_sensor(self, distances: Dict[str, object]) -> None:
        self.ultrasonic.ingest_esp32_distances(
            center_cm=distances.get("center_cm"),  # type: ignore[arg-type]
            left_cm=distances.get("left_cm"),  # type: ignore[arg-type]
            right_cm=distances.get("right_cm"),  # type: ignore[arg-type]
        )

    def _on_esp32_ip_learned(self, new_ip: str) -> None:
        with self._lock:
            self.cfg.tb6612.esp32_ip = new_ip
            try:
                self.cfg.save()
            except Exception:
                pass
            self._log_event(f"🔌 ESP32 Wi-Fi Auto-Connected ({new_ip} • UDP:4210 + Keep-Alive)")

    def _cancel_step_timer(self) -> None:
        tmr = self._step_move_timer
        self._step_move_timer = None
        if tmr is not None:
            try:
                tmr.cancel()
            except Exception:
                pass

    def emergency_stop(self, announce: bool = True) -> Dict[str, object]:
        with self._lock:
            self._cancel_step_timer()
            self._path_cruise_active = False
            self._cruise_bypass_phase = None
            self.motors.brake()
            self.target_id = None
            self._resume_nav_state = None
            self.state = RobotState.EMERGENCY_STOP
            if announce:
                self.announce(
                    "ආරක්ෂාව සඳහා රොබෝ ගමන මේ මොහොතේ නතර කළා.",
                    "Emergency stop activated.",
                    tone="error",
                )
            return {"ok": True, "state": self.state.value, "motors": self.motors.status()}

    def reset_to_idle(self) -> Dict[str, object]:
        with self._lock:
            self._cancel_step_timer()
            self._path_cruise_active = False
            self._cruise_bypass_phase = None
            self.motors.stop()
            self.target_id = None
            self.active_order_id = None
            self.current_station_id = 0
            self._resume_nav_state = None
            self._table_wait_started = None
            self.state = RobotState.IDLE
            self._log_event("State reset to IDLE.")
            return {"ok": True, "state": self.state.value}

    def manual_drive(self, direction: str, speed: float = 0.45, cancel_timer: bool = True) -> Dict[str, object]:
        with self._lock:
            if cancel_timer:
                self._cancel_step_timer()
            if direction == "stop":
                self._path_cruise_active = False
                self._cruise_bypass_phase = None
                self.motors.stop()
                if self.state == RobotState.MANUAL_OVERRIDE:
                    self.state = RobotState.IDLE
                return {"ok": True, "state": self.state.value, "path_cruise": False, "motors": self.motors.status()}

            self.target_id = None
            self.state = RobotState.MANUAL_OVERRIDE
            if direction == "path_cruise":
                self._path_cruise_active = True
                self._cruise_bypass_phase = None
                px = float(self.latest_scene_info.get("path_center_x", 0.0))
                steer = max(-0.18, min(0.18, 0.22 * px))
                base = max(0.36, min(0.75, speed))
                self.motors.drive(base + steer, base - steer)
                return {"ok": True, "state": self.state.value, "path_cruise": True, "motors": self.motors.status()}

            self._path_cruise_active = False
            self._cruise_bypass_phase = None
            if direction in ("forward", "forward_continuous"):
                self.motors.forward(speed)
            elif direction == "backward":
                self.motors.backward(speed)
            elif direction == "left":
                self.motors.turn_left(speed * 0.88)
            elif direction in ("right", "around"):
                self.motors.turn_right(speed * 0.88)
            else:
                self.motors.stop()
            return {"ok": True, "state": self.state.value, "path_cruise": False, "motors": self.motors.status()}

    def handle_voice_interaction(
        self,
        audio_bytes: Optional[bytes] = None,
        audio_mime: str = "audio/webm",
        text_hint: str = "",
        surface: str = "robot_head",
        table_id: int = 1,
        cart: Optional[List[Dict[str, object]]] = None,
        manual_tap: bool = False,
    ) -> Dict[str, object]:
        """100% Automatic Voice AI handler for Menu, Full Voice Ordering, Free Table Finder, and Kitchen."""
        import base64
        import re

        active_orders = self.orders.list_orders(active_only=True)
        table_avail = self.orders.get_table_availability()

        now_m = time.monotonic()
        with self._lock:
            cam_live = (self._last_real_frame_ts > 0) and ((now_m - self._last_real_frame_ts) <= 6.0)
            g_seen = bool(self.guest_detected and (now_m - self._last_guest_seen_ts) <= 3.0)
            g_cnt = int(self.guest_count) if g_seen else (1 if g_seen else 0)
            gx_now = float(self.guest_x_norm)
            pos_si = "කෙලින්ම ඉදිරියෙන්" if abs(gx_now) < 0.25 else ("වම් පසින්" if gx_now < 0 else "දකුණු පසින්")
            vision_context = {
                "camera_live": cam_live,
                "guest_detected": g_seen,
                "guest_count": max(1, g_cnt) if g_seen else 0,
                "guest_position_si": pos_si,
                "guest_shirt_color_si": self.guest_shirt_color_si if g_seen else "",
                "visual_obstacle_ahead": bool(self.latest_scene_info.get("visual_obstacle_ahead", False)),
                "low_light": bool(self.latest_scene_info.get("low_light", False)),
            }
            raw_bgr_snap = self.latest_raw_bgr if cam_live else None
            prev_discussed = dict(self.last_discussed_item) if self.last_discussed_item else None

        camera_jpeg = b""
        if raw_bgr_snap is not None:
            try:
                sm_vis = cv2.resize(raw_bgr_snap, (320, 240))
                ok_j, enc_j = cv2.imencode(".jpg", sm_vis, [int(cv2.IMWRITE_JPEG_QUALITY), 68])
                if ok_j:
                    camera_jpeg = enc_j.tobytes()
            except Exception:
                camera_jpeg = b""

        ai = understand_voice_turn(
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
            text_hint=text_hint,
            menu=self.orders.menu,
            surface=surface,
            table_id=table_id,
            active_orders=active_orders,
            manual_tap=manual_tap,
            cart=cart or [],
            table_availability=table_avail,
            chat_history=list(self.chat_history),
            vision_context=vision_context,
            camera_jpeg=camera_jpeg,
            last_discussed_item=prev_discussed,
        )
        if ai.get("ignore"):
            return {"ok": True, "ignore": True}

        intent = str(ai.get("intent") or "UNKNOWN").upper()
        transcript = str(ai.get("transcript") or text_hint or "").strip()
        tr_low = transcript.lower()
        lang = str(ai.get("lang") or "si")
        reply = str(ai.get("reply") or "").strip()
        target_tbl = ai.get("table_id") if ai.get("table_id") is not None else ai.get("target_id")

        # Deterministic Sinhala phonetic parser fallback so spoken menu/food/order/table commands NEVER miss
        det_fallback: Dict[str, object] = (
            parse_voice_command(
                transcript,
                menu=self.orders.menu,
                surface=surface,
                last_discussed_item=prev_discussed,
            )
            if transcript
            else {"intent": "UNKNOWN", "items": []}
        )
        if intent in ("UNKNOWN", "CHAT") and str(det_fallback.get("intent") or "UNKNOWN") != "UNKNOWN":
            intent = str(det_fallback["intent"]).upper()
            if target_tbl is None and det_fallback.get("target_id") is not None:
                target_tbl = det_fallback.get("target_id")
            if not ai.get("filter_query") and det_fallback.get("filter_query") is not None:
                ai["filter_query"] = det_fallback.get("filter_query")
            if not ai.get("note") and det_fallback.get("note"):
                ai["note"] = det_fallback.get("note")
            if not ai.get("move_dir") and det_fallback.get("move_dir"):
                ai["move_dir"] = det_fallback.get("move_dir")
            if not ai.get("device_action") and det_fallback.get("device_action"):
                ai["device_action"] = det_fallback.get("device_action")
            if not ai.get("autonomy_action") and det_fallback.get("autonomy_action"):
                ai["autonomy_action"] = det_fallback.get("autonomy_action")

        eff_table = int(target_tbl) if target_tbl in range(1, 9) else max(1, min(8, int(table_id or 1)))
        set_table: Optional[int] = int(target_tbl) if target_tbl in range(1, 9) else None

        # Resolve menu items by exact id, Sinhala/English name (phonetic-normalized), OR fallback transcript scan
        from voice.voice_assistant import normalize_sinhala_phonetic

        menu_by_id = {m["id"]: m for m in self.orders.menu}
        resolved_items: List[Dict[str, object]] = []
        raw_candidates = list(ai.get("items") or []) or list(det_fallback.get("items") or [])
        for raw_it in raw_candidates:
            mid = str(raw_it.get("id") or "").strip()
            meta = menu_by_id.get(mid)
            if meta is None and mid:
                mid_norm = normalize_sinhala_phonetic(mid)
                meta = next(
                    (
                        m
                        for m in self.orders.menu
                        if normalize_sinhala_phonetic(m["name_si"]) == mid_norm
                        or m["name_en"].lower() == mid.lower()
                    ),
                    None,
                )
            if meta:
                resolved_items.append(
                    {
                        "id": meta["id"],
                        "name_si": meta["name_si"],
                        "name_en": meta["name_en"],
                        "price_lkr": meta["price_lkr"],
                        "qty": max(1, int(raw_it.get("qty") or 1)),
                    }
                )
        if not resolved_items and transcript and intent != "CHAT":
            resolved_items = match_spoken_menu_items(transcript, self.orders.menu)
        if resolved_items and intent not in (
            "ASK_PRICE",
            "ASK_FOOD_INFO",
            "CHAT",
            "REMOVE_FROM_CART",
            "PLACE_ORDER",
            "PLACE_ORDER_DIRECT",
        ):
            intent = "ADD_TO_CART"

        # Hard guarantee: if guest explicitly asked for the food menu ("මෙනු එක" / "menu") and didn't ask to close it
        if intent in ("UNKNOWN", "CHAT") and re.search(
            r"(මෙනු|මෙනූ|\bmenu\b|කෑම\s*ලැයිස්තුව|^මොනවද\s*තියෙන්නේ\??$|කන්න\s*මොනවද)",
            tr_low.strip(),
        ):
            if not re.search(r"(වහන්න|close|hide)", tr_low):
                intent = "OPEN_MENU"

        ui_action: Optional[str] = None
        filter_query: Optional[str] = None
        order_note: Optional[str] = str(ai.get("note") or "").strip() or None
        created_order: Optional[Dict[str, object]] = None
        clear_cart = False
        cart_add: List[Dict[str, object]] = []
        cart_remove: List[str] = []

        taught_match = self.teachings.match_taught_rule(transcript) if transcript else None
        if taught_match is not None and intent != "EMERGENCY_STOP":
            intent = "TAUGHT_RULE"

        self._log_event(f"🎙️ [{surface}] '{transcript}' -> {intent}")

        if intent == "TAUGHT_RULE" and taught_match is not None:
            reply = str(taught_match.get("answer_si") or reply)
            t_act = str(taught_match.get("action") or "NONE").upper()
            t_tbl = taught_match.get("target_table")
            if t_act == "OPEN_MENU":
                ui_action = "OPEN_MENU_AND_NARRATE"
                filter_query = ""
            elif t_act == "GOTO_TABLE" and t_tbl is not None:
                self.dispatch_to_destination(int(t_tbl), announce=False)
            elif t_act == "REPLAY_ROUTE" and t_tbl is not None:
                self.teachings.replay_route_async(
                    int(t_tbl),
                    lambda d, spd: self.manual_drive(d, spd, cancel_timer=False),
                    lambda: self.state == RobotState.EMERGENCY_STOP,
                )

        elif intent == "AUTONOMY_CONTROL":
            auto_act = str(ai.get("autonomy_action") or det_fallback.get("autonomy_action") or "AUTONOMY_ON").upper()
            if auto_act == "AUTONOMY_OFF":
                self.set_autonomous_mode(False)
                reply = "හරි, ස්වයං පාලන ප්‍රකාරය තාවකාලිකව නතර කළා."
            else:
                self.set_autonomous_mode(True)
                self.try_dispatch_next_queued_order(announce=False)
                reply = "බොහොම හොඳයි, සම්පූර්ණ ස්වයං පාලන ප්‍රකාරය දැන් සක්‍රීයයි. අමුත්තන් පිළිගැනීම, ආහාර ඇණවුම් සහ මේස වෙත බෙදාහැරීම මම ස්වයංක්‍රීයවම සිදු කරනවා."

        elif intent == "EMERGENCY_STOP":
            self.emergency_stop(announce=False)
            reply = "හරි, ආරක්ෂාව සඳහා රොබෝ ගමන මේ මොහොතේම නතර කළා."

        elif intent == "DEVICE_CONTROL":
            dev_act = str(ai.get("device_action") or "").upper()
            ui_action = dev_act
            if dev_act == "SPEED_UP":
                self.cfg.tb6612.max_speed = round(min(1.0, self.cfg.tb6612.max_speed + 0.15), 2)
                self.cfg.navigation.base_speed = round(min(0.85, self.cfg.navigation.base_speed + 0.12), 2)
                self.cfg.save()
                reply = f"බොහොම හොඳයි, ESP32 මෝටර් වේගය සියයට {int(self.cfg.tb6612.max_speed * 100)} දක්වා වැඩි කළා."
            elif dev_act == "SPEED_DOWN":
                self.cfg.tb6612.max_speed = round(max(0.35, self.cfg.tb6612.max_speed - 0.15), 2)
                self.cfg.navigation.base_speed = round(max(0.28, self.cfg.navigation.base_speed - 0.10), 2)
                self.cfg.save()
                reply = f"හරි, ESP32 මෝටර් වේගය සියයට {int(self.cfg.tb6612.max_speed * 0.999 * 100)} දක්වා මඳක් අඩු කළා."
            elif dev_act == "ESP32_TEST":
                def _pulse():
                    self.manual_drive("left", 0.48)
                    time.sleep(0.45)
                    self.manual_drive("right", 0.48)
                    time.sleep(0.45)
                    self.manual_drive("stop", 0.0)

                threading.Thread(target=_pulse, daemon=True).start()
                esp_ip = self.motors.esp32.esp32_ip
                reply = (
                    f"හරි, ESP32 මෝටර් වම් සහ දකුණු පසට ක්‍රියාත්මක කර පරීක්ෂා කරනවා. "
                    + (f"දැනට ESP32 උපාංගය {esp_ip} ලිපිනයට සම්බන්ධයි." if esp_ip else "Wi-Fi හරහා ESP32 උපාංගය ස්වයංක්‍රීයව සොයමින් සිටිනවා.")
                )
            elif dev_act == "ESP32_SCAN":
                threading.Thread(target=self.motors.esp32.discover_on_wifi_now, args=(True,), daemon=True).start()
                reply = "හරි, එකම Wi-Fi ජාලයේ ඇති ESP32 උපාංගය ස්වයංක්‍රීයව සොයා සම්බන්ධ කරගනිමින් සිටිනවා."
            else:
                dev_replies = {
                    "TORCH_ON": "හරි, ඉදිරිපස ආලෝක විදුලි පන්දම දැල්වුවා.",
                    "TORCH_OFF": "හරි, විදුලි පන්දම නිවා දැමුවා.",
                    "CAMERA_ON": "බොහොම හොඳයි, සජීවී කැමරා ඇස් දැන් ක්‍රියාත්මකයි.",
                    "CAMERA_OFF": "හරි, දුරකථන කැමරාව තාවකාලිකව නතර කළා.",
                    "FRONT_CAMERA": "හරි, ඉදිරිපස මුහුණත කැමරාවට මාරු කළා.",
                    "REAR_CAMERA": "හරි, පසුපස මාර්ග කැමරාවට මාරු කළා.",
                    "FLIP_CAMERA": "හරි, කැමරා දිශාව මාරු කළා.",
                    "EXPAND_CAMERA": "හරි, සජීවී කැමරා දසුන විශාල කර පෙන්වනවා.",
                    "SHOW_CONTROLS": "හරි, රොබෝ චලන පාලක බොත්තම් පුවරුව විවෘත කළා.",
                    "HIDE_CONTROLS": "හරි, චලන පාලක පුවරුව වැසුවා.",
                    "VOL_UP": "බොහොම හොඳයි, මගේ කටහඬේ ශබ්දය වැඩි කළා.",
                    "VOL_DOWN": "හරි, මගේ කටහඬේ ශබ්දය මඳක් අඩු කළා.",
                    "SHOW_KITCHEN": "හරි, මුළුතැන්ගෙයි ඇණවුම් තිරය විවෘත කරනවා.",
                    "SHOW_MARKERS": "හරි, මේස අරුකෝ මාකර් පිටුව විවෘත කරනවා.",
                    "SHOW_ADMIN": "හරි, රොබෝ පාලක ඇඩ්මින් පිටුව විවෘත කරනවා.",
                    "SHOW_CONSOLE": "හරි, රොබෝ පාලක ඇඩ්මින් පිටුව විවෘත කරනවා.",
                    "SHOW_FACE": "හරි, නැවත ප්‍රධාන රොබෝ මුහුණත පෙන්වනවා.",
                    "SELF_UPDATE": "හරි, නවතම පද්ධති යාවත්කාලීනය ලබාගන්නවා.",
                }
                reply = reply or dev_replies.get(dev_act, "හරි, එම විධානය ක්‍රියාත්මක කළා.")

        elif intent == "STEP_MOVE":
            mdir = str(ai.get("move_dir") or "forward").lower()
            drive_spd = max(0.48, min(0.85, self.cfg.navigation.base_speed + 0.08))
            self.manual_drive(mdir, drive_spd, cancel_timer=True)
            if mdir not in ("forward_continuous", "path_cruise"):
                dur = 1.65 if mdir in ("forward", "backward") else (1.45 if mdir == "around" else 0.85)
                tmr = threading.Timer(dur, lambda: self.manual_drive("stop", 0.0, cancel_timer=False))
                tmr.daemon = True
                self._step_move_timer = tmr
                tmr.start()
            dir_si = {
                "path_cruise": "කැමරාවෙන් ඉදිරි මාර්ගය හඳුනාගෙන බාධක මගහරිමින් ස්වයංක්‍රීයව ගමන් කරනවා",
                "forward_continuous": "දිගටම ඉදිරියට ගමන් කරනවා",
                "forward": "ඉදිරියට පැමිණෙනවා",
                "backward": "පසුපසට යනවා",
                "left": "වම් පසට හැරෙනවා",
                "right": "දකුණු පසට හැරෙනවා",
                "around": "ආපසු හැරෙනවා",
            }.get(mdir, "ගමන් කරනවා")
            reply = reply or f"හරි, මම දැන් {dir_si}."

        elif intent == "CHECK_FREE_TABLES":
            ui_action = "SHOW_TABLES"
            avail_now = self.orders.get_table_availability()
            free_list = avail_now["free_tables"]
            if target_tbl in range(1, 9):
                asked_tbl = int(target_tbl)
                if asked_tbl in free_list:
                    set_table = asked_tbl
                    reply = reply or (
                        f"ඔව්, මේස අංක {asked_tbl} මේ අවස්ථාවේ නිදහස්ව තිබෙනවා. "
                        f"ඔබට මේස අංක {asked_tbl} හි සුවපහසුවෙන් අසුන් ගන්න පුළුවන්."
                    )
                elif free_list:
                    rec = free_list[0]
                    set_table = rec
                    free_str = format_sinhala_number_list(free_list)
                    reply = reply or (
                        f"සමාවෙන්න, මේස අංක {asked_tbl} මේ මොහොතේ කාර්යබහුලයි. "
                        f"නමුත් මේස අංක {free_str} නිදහස්ව තිබෙනවා. මම ඔබට මේස අංක {rec} නිර්දේශ කරනවා."
                    )
                else:
                    reply = reply or "සමාවෙන්න, මේ අවස්ථාවේ අපගේ මේස අටම පිරී පවතිනවා. කරුණාකර සුළු මොහොතක් රැඳී සිටින්න."
            else:
                if free_list:
                    rec = free_list[0]
                    set_table = rec
                    if len(free_list) == 8:
                        reply = reply or "ආයුබෝවන්! මේ අවස්ථාවේ මේස අංක 1 සිට 8 දක්වා සියලුම මේස නිදහස්ව පවතිනවා. ඔබ කැමති මේසයක සුවපහසුවෙන් අසුන් ගන්න පුළුවන්."
                    else:
                        free_str = format_sinhala_number_list(free_list)
                        reply = reply or f"මේ අවස්ථාවේ මේස අංක {free_str} නිදහස්ව පවතිනවා. ඔබට මේස අංක {rec} හි පහසුවෙන් අසුන් ගන්න පුළුවන්."
                else:
                    reply = reply or "සමාවෙන්න, මේ අවස්ථාවේ අපගේ මේස අටම පිරී පවතිනවා. කරුණාකර සුළු මොහොතක් රැඳී සිටින්න."

        elif intent == "MARK_TABLE_FREE":
            ui_action = "SHOW_TABLES"
            self.orders.set_table_occupied(eff_table, False)
            reply = reply or f"බොහොම හොඳයි, මේස අංක {eff_table} දැන් නිදහස් මේසයක් ලෙස සටහන් කළා."

        elif intent == "SET_TABLE":
            ui_action = "SHOW_TABLES"
            set_table = eff_table
            reply = reply or f"බොහොම හොඳයි, ඔබගේ මේසය ලෙස මේස අංක {eff_table} තෝරා ගත්තා. ඔබට අවශ්‍ය ආහාර හෝ නිර්දේශ මගෙන් විමසන්න."

        elif intent == "OPEN_MENU":
            ui_action = "OPEN_MENU_AND_NARRATE"
            filter_query = ""
            reply = reply or (
                "සිරිදේවි හෝටලයේ සම්පූර්ණ ආහාර මෙනුව දැන් තිරයේ පෙන්වනවා. "
                "මම ඔබට කාණ්ඩ වශයෙන් විස්තර කරන්නම්, ඔබ කැමති ඕනෑම ආහාරයක් හෝ මගේ නිර්දේශයක් අවශ්‍ය නම් කියන්න."
            )

        elif intent == "FILTER_MENU":
            ui_action = "FILTER_MENU_AND_NARRATE"
            filter_query = str(ai.get("filter_query") or "")
            if filter_query:
                matched_groups = self.orders.get_categorized_menu(filter_query)
                if matched_groups:
                    reply = reply or f"හරි, {matched_groups[0]['title_si']} කාණ්ඩය දැන් තිරයේ පෙන්වන ගමන් ඔබට විස්තර කරන්නම්."
                else:
                    reply = reply or "හරි, ඔබ ඉල්ලූ ආහාර කාණ්ඩය දැන් තිරයේ පෙන්වනවා."
            else:
                ui_action = "OPEN_MENU_AND_NARRATE"
                reply = reply or "සිරිදේවි හෝටලයේ සියලුම ආහාර කාණ්ඩ දැන් තිරයේ පෙන්වන ගමන් විස්තර කරන්නම්."

        elif intent == "CLOSE_MENU":
            ui_action = "CLOSE_MENU"
            reply = reply or "බොහොම හොඳයි, ආහාර මෙනුව වැසුවා."

        elif intent == "SCROLL_DOWN":
            ui_action = "SCROLL_DOWN"
            reply = reply or "මෙනුවේ පහළ තිබෙන ආහාර කාණ්ඩ පෙන්වනවා."

        elif intent == "SCROLL_UP":
            ui_action = "SCROLL_UP"
            reply = reply or "මෙනුවේ ඉහළ තිබෙන ආහාර කාණ්ඩ පෙන්වනවා."

        elif intent == "ASK_PRICE" and resolved_items:
            with self._lock:
                self.last_discussed_item = dict(resolved_items[0])
            price_parts = [f"{i['name_si']} එකක මිල රුපියල් {i['price_lkr']} යි" for i in resolved_items]
            reply = reply or (". ".join(price_parts) + ". මම එය ඔබගේ ඇණවුමට එක් කරන්නද?")

        elif intent == "ASK_FOOD_INFO" and resolved_items:
            with self._lock:
                self.last_discussed_item = dict(resolved_items[0])
            it0 = resolved_items[0]
            if not reply:
                reply = (
                    f"ඔව්, අප සතුව උණුසුම් ප්‍රණීත {it0['name_si']} දැන් තිබෙනවා. "
                    f"එකක මිල රුපියල් {it0['price_lkr']} යි. ඔබගේ රුචිකත්වය අනුව සැර අඩුවෙන් හෝ වැඩියෙන් සකසා දෙන්න පුළුවන්. ඔබට එය ඇණවුමට එක් කරන්නද?"
                )

        elif intent == "SET_ORDER_NOTE" and order_note:
            ui_action = "SET_NOTE"
            reply = reply or f"බොහොම හොඳයි, ඔබගේ ඇණවුමට {order_note} යන විශේෂ සටහන එක් කළා."

        elif intent == "CHECK_ORDER_STATUS":
            tbl_orders = [o for o in self.orders.list_orders(active_only=False) if int(o["table_id"]) == eff_table]
            if not tbl_orders:
                reply = reply or f"මේස අංක {eff_table} සඳහා තවම ඇණවුමක් සටහන් වී නැහැ. ඔබට ගැළපෙන ආහාරයක් මම තෝරා දෙන්නද?"
            else:
                latest = tbl_orders[0]
                st_si = {
                    "PENDING": "පරිපාලක අංශයට සහ මුළුතැන්ගෙයට ලැබී තිබෙනවා, දැන් සකස් කිරීම අරඹනවා",
                    "PREPARING": "මේ මොහොතේ මුළුතැන්ගෙයි උණුසුම්ව පිසිමින් පවතිනවා",
                    "READY_FOR_ROBOT": "සකස් කර අවසන්, සුළු මොහොතකින් ඔබ වෙත රැගෙන එනවා",
                    "DELIVERING": "මම දැන් ඔබගේ මේසය වෙත රැගෙන පැමිණෙමින් සිටිනවා",
                    "DELIVERED": "ඔබගේ මේසය වෙත පිළිගන්වා අවසන්",
                }.get(str(latest["status"]), "සකස් වෙමින් පවතිනවා")
                reply = reply or f"මේස අංක {eff_table} හි ඇණවුම් අංක {latest['order_id']} {st_si}."

        elif intent == "ADD_TO_CART" and resolved_items:
            ui_action = "SHOW_CUSTOMER_ORDER"
            cart_add = resolved_items
            with self._lock:
                self.last_discussed_item = dict(resolved_items[-1])
            names_si = " සහ ".join(f"{i['name_si']} {i['qty']}ක්" for i in resolved_items)
            sub_add = sum(int(i["price_lkr"]) * int(i["qty"]) for i in resolved_items)
            reply = reply or (
                f"හරි, {names_si} ඔබගේ ඇණවුමට එක් කළා, එහි වටිනාකම රුපියල් {sub_add} යි. "
                f"තවත් ආහාර හෝ බීම වර්ගයක් එක් කරන්නද, නැතිනම් ඇණවුම මුළුතැන්ගෙයට යොමු කරන්නද?"
            )

        elif intent == "REMOVE_FROM_CART" and resolved_items:
            ui_action = "SHOW_CUSTOMER_ORDER"
            cart_remove = [str(i["id"]) for i in resolved_items]
            names_si = ", ".join(str(i["name_si"]) for i in resolved_items)
            reply = reply or f"හරි, {names_si} ඔබගේ ඇණවුමෙන් ඉවත් කළා."

        elif intent == "CLEAR_CART":
            clear_cart = True
            reply = reply or "ඔබ තෝරාගත් ආහාර ලැයිස්තුව ඉවත් කළා. ඔබ කැමති අලුත් ආහාරයක් මම තෝරා දෙන්නද?"

        elif intent == "READ_CART":
            cur_cart = cart or []
            if not cur_cart:
                ui_action = "OPEN_MENU_AND_NARRATE"
                reply = reply or "දැනට ඔබගේ ඇණවුමේ ආහාර කිසිවක් නැහැ. මම ආහාර මෙනුව පෙන්වනවා, ඔබට ගැළපෙන ආහාරයක් තේරීමටත් මට උදව් කරන්න පුළුවන්."
            else:
                ui_action = "SHOW_CUSTOMER_ORDER"
                total = 0
                parts = []
                for c in cur_cart:
                    meta = menu_by_id.get(str(c.get("id", "")))
                    qty = max(1, int(c.get("qty", 1)))
                    if meta:
                        total += int(meta["price_lkr"]) * qty
                        parts.append(f"{meta['name_si']} {qty}ක්")
                reply = reply or f"ඔබගේ ඇණවුමේ {', '.join(parts)} තිබෙනවා. මුළු මුදල රුපියල් {total} යි. මෙය දැන් මුළුතැන්ගෙයට යොමු කරන්නද?"

        elif intent in ("PLACE_ORDER", "PLACE_ORDER_DIRECT"):
            merged_map: Dict[str, Dict[str, object]] = {}
            for c in (cart or []):
                cid = str(c.get("id") or "")
                if cid in menu_by_id:
                    merged_map[cid] = {"id": cid, "qty": max(1, int(c.get("qty") or 1))}
            for it in resolved_items:
                cid = str(it["id"])
                if cid in merged_map:
                    merged_map[cid]["qty"] = int(merged_map[cid]["qty"]) + int(it["qty"])
                else:
                    merged_map[cid] = {"id": cid, "qty": int(it["qty"])}
            order_items = list(merged_map.values())

            if order_items:
                created_order = self.orders.create_order(
                    table_id=eff_table,
                    items=order_items,
                    note=order_note or "",
                    source="customer_voice",
                    mark_ready=False,
                )
                clear_cart = True
                ui_action = "ORDER_SENT_TO_ADMIN_AND_KITCHEN"
                self._log_event(
                    f"🧾 පාරිභෝගික හඬ ඇණවුම #{created_order['order_id']} (මේස {eff_table}, රු.{created_order['total_lkr']}) -> Admin + Kitchen වෙත යැව්වා!"
                )
                reply = reply or (
                    f"බොහොම ස්තූතියි! මේස අංක {eff_table} සඳහා ඔබගේ ඇණවුම් අංක {created_order['order_id']} "
                    f"පරිපාලක අංශයට සහ මුළුතැන්ගෙයට සාර්ථකව යොමු කළා. මුළු මුදල රුපියල් {created_order['total_lkr']} යි. ආහාර සූදානම් වූ විගස මම ඔබගේ මේසයටම රැගෙන එනවා."
                )
            else:
                ui_action = "OPEN_MENU_AND_NARRATE"
                reply = reply or "තවම ඇණවුමට ආහාර එක් කර නැහැ. මම ආහාර මෙනුව තිරයේ පෙන්වනවා, ඔබට කැමති ආහාරය හෝ මගේ නිර්දේශය විමසන්න."

        elif intent == "KITCHEN_DISPATCH":
            marked = self.orders.mark_table_latest_ready(eff_table)
            if marked:
                self.try_dispatch_next_queued_order(announce=False)
                reply = reply or f"බොහොම හොඳයි, මේස අංක {eff_table} ආහාර ඇණවුම රැගෙන මම දැන් පිටත් වෙනවා."
            else:
                self.dispatch_to_destination(eff_table, announce=False)
                reply = reply or f"හරි, මම දැන් මේස අංක {eff_table} වෙත පිටත් වෙනවා."

        elif intent == "RETURN_HOME":
            self.dispatch_to_destination(0, announce=False)
            reply = reply or "හරි, මම දැන් නැවත මුළුතැන්ගෙය වෙත පැමිණෙනවා."

        elif intent == "GOTO_TABLE" and target_tbl is not None:
            dest_id = int(target_tbl)
            self.dispatch_to_destination(dest_id, announce=False)
            dname = self.cfg.destinations.get(dest_id, {}).get("name_si", f"මේස අංක {dest_id}")
            reply = reply or f"හරි, මම දැන් {dname} වෙත පැමිණෙනවා."

        elif intent == "CONFIRM_PICKUP":
            if self.state == RobotState.WAITING_AT_TABLE:
                self.confirm_order_picked_up(announce=False)
                reply = "බොහොම ස්තූතියි! ඔබට සුබ ආහාර වේලක් වේවා. මම දැන් නැවත මුළුතැන්ගෙය වෙත යනවා."
            elif re.search(r"(ගත්තා|ලැබුණා|හරි\s*යන්න|picked\s*up)", tr_low):
                self.dispatch_to_destination(0, announce=False)
                reply = "බොහොම ස්තූතියි! ඔබට සුබ ආහාර වේලක් වේවා. මම දැන් නැවත මුළුතැන්ගෙය වෙත යනවා."
            else:
                intent = "CHAT"
                reply = (
                    "බොහොම ස්තූතියි! ඔබ සමඟ නිදහසේ කතා කිරීමට සහ ඔබට සේවය කිරීමට ලැබීම මට ලොකු සතුටක්. තවත් ඕනෑම දෙයක් ගැන නිදහසේ විමසන්න."
                    if lang == "si"
                    else "Thank you so much! It is a genuine pleasure chatting with you—feel free to ask me about anything at all."
                )

        elif intent == "CHAT" and reply:
            pass
        else:
            intent = "CHAT"
            reply = reply or answer_open_domain_fallback(
                transcript, lang=lang, chat_history=list(self.chat_history)
            )

        if transcript:
            self.chat_history.append({"role": "user", "text": transcript})
        if reply:
            self.chat_history.append({"role": "assistant", "text": reply})

        menu_narration: List[Dict[str, object]] = []
        if ui_action in ("OPEN_MENU_AND_NARRATE", "FILTER_MENU_AND_NARRATE"):
            groups = self.orders.get_categorized_menu(filter_query or "")
            menu_narration = [
                {
                    "category": g["category"],
                    "slug": g["slug"],
                    "title_si": g["title_si"],
                    "icon": g["icon"],
                    "count": g["count"],
                    "narration_si": g["narration_si"],
                }
                for g in groups
            ]

        try:
            speech_segments, audio_out, out_mime, tts_engine = speech_queue.synthesize_sentences(reply, lang=lang)
        except Exception as tts_exc:
            logger.warning("TTS synthesis fallback to text-only (%s)", tts_exc)
            speech_segments, audio_out, out_mime, tts_engine = ([], b"", "audio/mpeg", "browser_fallback")
        audio_b64 = base64.b64encode(audio_out).decode("ascii") if audio_out else ""
        if audio_out:
            self.local_tts.play_bytes_async(audio_out, out_mime)

        # NOTE: Do NOT increment self._speech_seq here!
        # speech_segments / audio_b64 are returned directly to WaiterVoiceController; bumping _speech_seq would
        # cause pollTelemetry() on /api/status to play a second overlapping <audio> echo!
        self._log_event(f"🔊 [{tts_engine} ×{len(speech_segments)} sent] {reply}")

        return {
            "ok": True,
            "ignore": False,
            "transcript": transcript,
            "reply": reply,
            "lang": lang,
            "intent": intent,
            "table_id": eff_table,
            "set_table": set_table,
            "ui_action": ui_action,
            "filter_query": filter_query,
            "menu_narration": menu_narration,
            "order_note": order_note,
            "cart_add": cart_add,
            "cart_remove": cart_remove,
            "clear_cart": clear_cart,
            "order": created_order,
            "table_availability": self.orders.get_table_availability(),
            "speech_segments": speech_segments,
            "audio_b64": audio_b64,
            "audio_mime": out_mime,
            "voice_engine": tts_engine,
            "ai_engine": ai.get("engine", "local"),
            "autonomous_mode": self.autonomous_mode,
            "state": self.state.value,
        }

    def handle_voice_transcript(self, transcript: str) -> Dict[str, object]:
        return self.handle_voice_interaction(text_hint=transcript, surface="robot_head")

    # ------------------------------------------------------------------
    # Background 20 Hz Control Loop & Optional IP Webcam Capture Loop
    # ------------------------------------------------------------------
    def _orient_chassis_toward_customer(self, now_mono: float) -> None:
        """Gently pivot Robot Siri's physical chassis toward an off-center customer so it faces them while conversing."""
        guest_fresh = self.guest_detected and (now_mono - self._last_guest_seen_ts) <= 1.2
        if not self.autonomous_mode or not guest_fresh:
            if self._orienting_to_guest:
                self.motors.stop()
                self._orienting_to_guest = False
            return

        safety = self.ultrasonic.evaluate_safety(
            visual_free_bias=float(self.latest_scene_info.get("visual_free_bias", 0.0))
        )
        if safety.get("zone") == "DANGER":
            if self._orienting_to_guest:
                self.motors.stop()
                self._orienting_to_guest = False
            return

        if self.guest_x_norm < -0.36:
            self.motors.turn_left(0.24)
            self._orienting_to_guest = True
        elif self.guest_x_norm > 0.36:
            self.motors.turn_right(0.24)
            self._orienting_to_guest = True
        elif self._orienting_to_guest and abs(self.guest_x_norm) <= 0.24:
            self.motors.stop()
            self._orienting_to_guest = False

    def step_control_once(self, now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else now
        with self._lock:
            if self.autonomous_mode:
                newly_ready = self.orders.advance_autonomous_orders(
                    now_mono=t,
                    auto_prep_sec=self.auto_kitchen_prep_sec,
                    auto_release_sec=self.auto_table_release_sec,
                )
                for ro in newly_ready:
                    self._log_event(
                        f"👨‍🍳 [Auto-Kitchen] Order #{ro['order_id']} (Table {ro['table_id']}) ready for delivery."
                    )

            if self.state in (RobotState.IDLE, RobotState.LISTENING):
                # Check if a ready order is waiting in the queue
                if self.orders.has_ready_orders() and (self.cfg.auto_dispatch_ready_orders or self.autonomous_mode):
                    if self._orienting_to_guest:
                        self.motors.stop()
                        self._orienting_to_guest = False
                    self.state = RobotState.IDLE
                    self.try_dispatch_next_queued_order()
                    return
                self._orient_chassis_toward_customer(t)
                return

            if self.state in (
                RobotState.NAVIGATING_TO_TABLE,
                RobotState.RETURNING_HOME,
                RobotState.OBSTACLE_PAUSED,
            ):
                self._orienting_to_guest = False
                if self.target_id is None:
                    self.motors.stop()
                    self.state = RobotState.IDLE
                    return

                frame_fresh = (t - self.last_frame_ts) <= 2.0 if self.last_frame_ts > 0 else False
                detections = self.latest_detections if frame_fresh else []
                if not frame_fresh:
                    self.navigator.visual_clearance_cm = None

                nav = self.navigator.step(self.target_id, detections, now=t)
                self.latest_nav_info = nav
                action = nav["action"]

                if action == "OBSTACLE_STOP":
                    if self.state != RobotState.OBSTACLE_PAUSED:
                        self._resume_nav_state = self.state
                        self.state = RobotState.OBSTACLE_PAUSED
                    if (t - self._last_obstacle_announce) > 6.0:
                        self._last_obstacle_announce = t
                        self.announce(
                            "කරුණාකර මඳක් ඉඩ ලබා දෙන්න, ඉදිරියෙන් බාධකයක් තිබෙනවා.",
                            "Obstacle ahead. Please kindly clear the way.",
                            tone="warn",
                        )
                elif action == "BYPASSING_OBSTACLE":
                    if self.state == RobotState.OBSTACLE_PAUSED and self._resume_nav_state is not None:
                        self.state = self._resume_nav_state
                        self._resume_nav_state = None
                        self._log_event(f"↪️ Bypassing obstacle via {nav.get('bypass_dir')} side.")
                else:
                    if self.state == RobotState.OBSTACLE_PAUSED and self._resume_nav_state is not None:
                        self.state = self._resume_nav_state
                        self._resume_nav_state = None
                        self._log_event("Obstacle cleared — resuming navigation.")

                    if action == "ARRIVED":
                        arrived_id = self.target_id
                        self.current_station_id = int(arrived_id) if arrived_id is not None else 0
                        dest = self.cfg.destinations.get(arrived_id, {})
                        if arrived_id == 0:
                            self.target_id = None
                            self.active_order_id = None
                            self.state = RobotState.IDLE
                            self.announce(
                                "මම මුළුතැන්ගෙය වෙත පැමිණියා. මීළඟ ඇණවුම ගෞරවයෙන් පිළිගැන්වීමට සූදානම්.",
                                "Arrived at the kitchen. Ready for the next order.",
                                tone="arrival",
                            )
                            self.try_dispatch_next_queued_order()
                        else:
                            self.state = RobotState.WAITING_AT_TABLE
                            self._table_wait_started = t
                            self.announce(
                                f"ආයුබෝවන්! {dest.get('name_si', 'මේසය')} වෙත ඔබගේ ආහාර ඇණවුම ගෞරවයෙන් රැගෙන පැමිණියා. කරුණාකර ඔබගේ ආහාරය පිළිගන්න.",
                                f"Arrived at {dest.get('name_en', 'table')}. Please enjoy your order.",
                                tone="arrival",
                            )
                    elif action == "SEARCH_TIMEOUT":
                        failed_id = self.target_id
                        self.target_id = None
                        self.state = RobotState.IDLE
                        self.announce(
                            f"සමාවෙන්න, මේස සලකුණ අංක {failed_id} පැහැදිලිව පෙනුණේ නැහැ. කරුණාකර මදක් පරීක්ෂා කරන්න.",
                            f"Could not locate ArUco marker ID {failed_id}. Stopping safely.",
                            tone="warn",
                        )

            elif self.state == RobotState.WAITING_AT_TABLE:
                self._orient_chassis_toward_customer(t)
                if not self._orienting_to_guest:
                    self.motors.stop()
                if (
                    self._table_wait_started is not None
                    and (t - self._table_wait_started) >= self.cfg.navigation.table_wait_timeout_sec
                ):
                    self._log_event("Table wait timeout elapsed — auto-returning to kitchen.")
                    self.confirm_order_picked_up()

            elif self.state == RobotState.MANUAL_OVERRIDE:
                frame_fresh = (t - self.last_frame_ts) <= 2.0 if self.last_frame_ts > 0 else False
                vis_cm = (
                    float(self.latest_scene_info.get("visual_clearance_cm", 180.0))
                    if frame_fresh and self.active_camera_backend != "virtual_preview"
                    else None
                )
                vis_bias = float(self.latest_scene_info.get("visual_free_bias", 0.0))
                safety = self.ultrasonic.evaluate_safety(
                    visual_free_bias=vis_bias,
                    visual_clearance_cm=vis_cm,
                )

                if self._path_cruise_active:
                    # Autonomous Camera Path Recognition + Active Obstacle Bypass!
                    base_spd = max(0.38, min(0.72, self.cfg.navigation.base_speed))
                    if self._cruise_bypass_phase == "TURN_AWAY":
                        elapsed = t - self._cruise_bypass_start
                        if elapsed < self.cfg.navigation.bypass_turn_sec:
                            if self._cruise_bypass_dir == "right":
                                self.motors.turn_right(0.40)
                            else:
                                self.motors.turn_left(0.40)
                            self.latest_nav_info = {
                                "action": "PATH_BYPASS_TURN",
                                "bypass_dir": self._cruise_bypass_dir,
                                "safety": safety,
                            }
                            return
                        if safety.get("zone") == "STOP":
                            # Keep turning away until path opens
                            self._cruise_bypass_start = t - (self.cfg.navigation.bypass_turn_sec * 0.5)
                            if self._cruise_bypass_dir == "right":
                                self.motors.turn_right(0.42)
                            else:
                                self.motors.turn_left(0.42)
                            return
                        self._cruise_bypass_phase = "PASS_FORWARD"
                        self._cruise_bypass_start = t

                    if self._cruise_bypass_phase == "PASS_FORWARD":
                        if safety.get("zone") == "STOP":
                            self._cruise_bypass_dir = str(safety.get("preferred_bypass", "right"))
                            self._cruise_bypass_phase = "TURN_AWAY"
                            self._cruise_bypass_start = t
                            return
                        if (t - self._cruise_bypass_start) < self.cfg.navigation.bypass_forward_sec:
                            self.motors.forward(base_spd * 0.85)
                            self.latest_nav_info = {
                                "action": "PATH_BYPASS_PASS",
                                "bypass_dir": self._cruise_bypass_dir,
                                "safety": safety,
                            }
                            return
                        self._cruise_bypass_phase = None

                    if safety.get("zone") == "STOP":
                        self._cruise_bypass_dir = str(safety.get("preferred_bypass", "right"))
                        self._cruise_bypass_phase = "TURN_AWAY"
                        self._cruise_bypass_start = t
                        if self._cruise_bypass_dir == "right":
                            self.motors.turn_right(0.40)
                        else:
                            self.motors.turn_left(0.40)
                        self.latest_nav_info = {
                            "action": "PATH_BYPASS_TURN",
                            "bypass_dir": self._cruise_bypass_dir,
                            "safety": safety,
                        }
                        if (t - self._last_obstacle_announce) > 7.0:
                            self._last_obstacle_announce = t
                            side_si = "දකුණු පසින්" if self._cruise_bypass_dir == "right" else "වම් පසින්"
                            self.announce(
                                f"ඉදිරියෙන් බාධකයක් පෙනෙනවා, මම {side_si} බාධකය මගහැර ඉදිරියට යනවා.",
                                f"Bypassing obstacle on the {self._cruise_bypass_dir}.",
                                tone="info",
                            )
                        return

                    # Clear path ahead -> steer smoothly along camera-detected open floor path_center_x!
                    px = float(self.latest_scene_info.get("path_center_x", 0.0))
                    spd = base_spd * float(safety.get("speed_factor", 1.0))
                    steer = max(-0.22, min(0.22, 0.25 * px))
                    self.motors.drive(spd + steer, spd - steer)
                    self.latest_nav_info = {
                        "action": "PATH_CRUISING",
                        "path_center_x": px,
                        "steer": round(steer, 3),
                        "safety": safety,
                    }
                    return

                if self.motors.left_speed > 0.05 and self.motors.right_speed > 0.05:
                    if safety.get("zone") == "STOP":
                        self._cancel_step_timer()
                        self.motors.brake()
                        self.state = RobotState.IDLE
                        self.announce(
                            "ඉදිරියෙන් බාධකයක් හඳුනාගත්තා. ආරක්ෂාව සඳහා මෝටර් නතර කළා.",
                            "Obstacle ahead during forward drive. Motors stopped safely.",
                            tone="warn",
                        )

    def _control_loop(self) -> None:
        while self._running:
            try:
                self.step_control_once()
            except Exception as exc:
                logger.exception("Control loop error: %s", exc)
            time.sleep(0.05)

    def _render_virtual_preview_frame(self) -> np.ndarray:
        """Render a hardware-safe 640x480 live OpenCV preview frame when no physical/phone camera is streaming yet."""
        frame = np.full((480, 640, 3), (32, 38, 54), dtype=np.uint8)
        # Floor perspective grid
        cv2.rectangle(frame, (0, 260), (640, 480), (44, 52, 70), -1)
        for gx in range(40, 640, 80):
            cv2.line(frame, (320 + int((gx - 320) * 0.35), 260), (gx, 480), (65, 82, 110), 1)
        for gy in (290, 335, 395, 460):
            cv2.line(frame, (0, gy), (640, gy), (60, 75, 100), 1)

        with self._lock:
            tgt = self.target_id
            st = self.state
            sim_motors = bool(getattr(self.motors, "simulation_mode", True))

        # ONLY draw simulated ArUco marker when GPIO motors are in simulation_mode (100% safe on real Pi GPIO!)
        if sim_motors:
            marker_id = int(tgt) if tgt is not None else 1
            if tgt != self._sim_zoom_target:
                self._sim_zoom_target = tgt
                self._sim_zoom_px = 105.0
            if st in (RobotState.NAVIGATING_TO_TABLE, RobotState.RETURNING_HOME) and tgt is not None:
                self._sim_zoom_px = min(268.0, self._sim_zoom_px + 14.0)
            else:
                self._sim_zoom_px = 120.0

            m_px = int(self._sim_zoom_px)
            aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
            marker = cv2.aruco.generateImageMarker(aruco_dict, marker_id, m_px)
            bordered = cv2.copyMakeBorder(marker, 14, 14, 14, 14, cv2.BORDER_CONSTANT, value=255)
            m_bgr = cv2.cvtColor(bordered, cv2.COLOR_GRAY2BGR)
            bh, bw = m_bgr.shape[:2]
            x0 = max(10, min(630 - bw, 320 - bw // 2))
            y0 = max(48, min(460 - bh, 195 - bh // 2))
            frame[y0 : y0 + bh, x0 : x0 + bw] = m_bgr
            cv2.putText(
                frame,
                f"LIVE ARUCO PREVIEW (ID {marker_id}) - Connect Phone/Pi Cam anytime",
                (26, 464),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.50,
                (0, 229, 255),
                1,
                cv2.LINE_AA,
            )
        else:
            cv2.putText(
                frame,
                "Robot Siri Ready - Open https://<Pi-IP>:8443 or plug USB/CSI/RTSP Camera",
                (18, 245),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (0, 229, 255),
                1,
                cv2.LINE_AA,
            )
        return frame

    def _external_camera_loop(self) -> None:
        """Auto-cascading camera engine:
        1) Phone/Tablet Browser Camera (/ws/camera or POST /api/camera_frame)
        2) Explicit RTSP / HTTP IP Webcam / V4L2 device configured in vision.camera_source
        3) Auto-probed Raspberry Pi cameras: local RTSP (:8554), CSI Ribbon (rpicam-vid / libcamera-vid), USB (/dev/video0..2)
        4) Hardware-safe Live OpenCV Preview Feed when headless (disabled during pytest).
        """
        import os
        from pathlib import Path
        import shutil
        import socket
        import subprocess
        import sys

        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;2500000|fflags;nobuffer")

        cap = None
        active_src: Optional[str] = None
        rpicam_proc: Optional[subprocess.Popen] = None
        rpicam_buf = bytearray()
        last_hw_probe_ts = 0.0

        def _release_local() -> None:
            nonlocal cap, active_src, rpicam_proc, rpicam_buf
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
                cap = None
            active_src = None
            if rpicam_proc is not None:
                try:
                    rpicam_proc.terminate()
                except Exception:
                    pass
                rpicam_proc = None
            rpicam_buf.clear()

        while self._running:
            now = time.monotonic()
            # 1. Yield immediately whenever Phone/Tablet browser camera is actively streaming frames!
            if (now - self._last_browser_frame_ts) <= 3.0:
                _release_local()
                time.sleep(0.3)
                continue

            desired_src = self.cfg.vision.camera_source.strip()

            # 2. If rpicam-vid / libcamera-vid CSI MJPEG pipe is active, read next JPEG frame
            if rpicam_proc is not None and rpicam_proc.poll() is None and rpicam_proc.stdout is not None:
                try:
                    chunk = rpicam_proc.stdout.read(8192)
                    if not chunk:
                        _release_local()
                        continue
                    rpicam_buf.extend(chunk)
                    soi = rpicam_buf.find(b"\xff\xd8")
                    eoi = rpicam_buf.find(b"\xff\xd9", soi + 2) if soi != -1 else -1
                    if soi != -1 and eoi != -1:
                        jpg_slice = bytes(rpicam_buf[soi : eoi + 2])
                        del rpicam_buf[: eoi + 2]
                        bgr = cv2.imdecode(np.frombuffer(jpg_slice, dtype=np.uint8), cv2.IMREAD_COLOR)
                        if bgr is not None:
                            self.active_camera_backend = "pi_csi_camera"
                            self.process_bgr_frame(bgr, is_simulated=False)
                    elif len(rpicam_buf) > 400_000:
                        rpicam_buf.clear()
                    continue
                except Exception:
                    _release_local()

            # 3. Explicit RTSP / IP Webcam / Device index
            if desired_src and desired_src not in ("phone_browser", "auto"):
                if desired_src != active_src or cap is None or not cap.isOpened():
                    _release_local()
                    if desired_src.isdigit():
                        cap = cv2.VideoCapture(int(desired_src), cv2.CAP_V4L2)
                        if not cap.isOpened():
                            cap = cv2.VideoCapture(int(desired_src))
                    else:
                        cap = cv2.VideoCapture(desired_src, cv2.CAP_FFMPEG)
                    active_src = desired_src
                    if not cap.isOpened():
                        _release_local()
                        time.sleep(1.2)
                        continue
                    self.active_camera_backend = f"stream:{desired_src[:24]}"
                    self._log_event(f"📷 Connected to camera stream: {desired_src}")

            # 4. Auto-probe Raspberry Pi hardware cameras every 6s when no active capture is open
            if cap is None and rpicam_proc is None and (now - last_hw_probe_ts) >= 6.0:
                last_hw_probe_ts = now
                # 4a. Probe local RTSP server on port 8554 (MediaMTX / rtsp-simple-server / v4l2rtspserver)
                rtsp_port_open = False
                try:
                    with socket.create_connection(("127.0.0.1", 8554), timeout=0.12):
                        rtsp_port_open = True
                except Exception:
                    rtsp_port_open = False
                if rtsp_port_open:
                    for r_url in (
                        os.environ.get("ROBOT_RTSP_URL", "").strip(),
                        "rtsp://127.0.0.1:8554/cam",
                        "rtsp://127.0.0.1:8554/stream",
                        "rtsp://127.0.0.1:8554/live.sdp",
                    ):
                        if not r_url:
                            continue
                        test_cap = cv2.VideoCapture(r_url, cv2.CAP_FFMPEG)
                        if test_cap.isOpened():
                            ok_r, fr_r = test_cap.read()
                            if ok_r and fr_r is not None:
                                cap = test_cap
                                active_src = r_url
                                self.active_camera_backend = "pi_rtsp"
                                self._log_event(f"📷 Auto-connected Raspberry Pi RTSP stream: {r_url}")
                                self.process_bgr_frame(fr_r, is_simulated=False)
                                break
                        test_cap.release()

                # 4b. Probe Raspberry Pi USB / V4L2 camera (/dev/video0..2)
                if cap is None:
                    for dev_idx in (0, 1, 2):
                        if not Path(f"/dev/video{dev_idx}").exists():
                            continue
                        test_cap = cv2.VideoCapture(dev_idx, cv2.CAP_V4L2)
                        if test_cap.isOpened():
                            ok_v, fr_v = test_cap.read()
                            if ok_v and fr_v is not None:
                                cap = test_cap
                                active_src = f"/dev/video{dev_idx}"
                                self.active_camera_backend = f"usb_video{dev_idx}"
                                self._log_event(f"📷 Auto-connected Raspberry Pi camera /dev/video{dev_idx}")
                                self.process_bgr_frame(fr_v, is_simulated=False)
                                break
                        test_cap.release()

                # 4c. Probe Raspberry Pi CSI Ribbon camera via rpicam-vid / libcamera-vid MJPEG pipe
                if cap is None:
                    csi_bin = shutil.which("rpicam-vid") or shutil.which("libcamera-vid")
                    if csi_bin:
                        try:
                            proc = subprocess.Popen(
                                [
                                    csi_bin,
                                    "--width",
                                    "640",
                                    "--height",
                                    "480",
                                    "--framerate",
                                    "15",
                                    "--codec",
                                    "mjpeg",
                                    "--nopreview",
                                    "-t",
                                    "0",
                                    "-o",
                                    "-",
                                ],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                            )
                            time.sleep(0.35)
                            if proc.poll() is None:
                                rpicam_proc = proc
                                self.active_camera_backend = "pi_csi_camera"
                                self._log_event(f"📷 Auto-started Raspberry Pi CSI camera via {Path(csi_bin).name}")
                                continue
                        except Exception:
                            pass

            # 5. Read from open cv2.VideoCapture if active
            if cap is not None and cap.isOpened():
                ok, frame = cap.read()
                if not ok or frame is None:
                    _release_local()
                    time.sleep(0.25)
                    continue
                if frame.shape[1] > 640:
                    scale = 640.0 / frame.shape[1]
                    frame = cv2.resize(frame, (640, int(frame.shape[0] * scale)))
                self.process_bgr_frame(frame, is_simulated=False)
                time.sleep(0.035)
                continue

            # 6. Hardware-safe Live Virtual Preview stream when no physical/phone camera is connected (skipped in pytest)
            is_pytest = ("pytest" in sys.modules) or bool(os.environ.get("PYTEST_CURRENT_TEST"))
            if not is_pytest and (now - self._last_real_frame_ts) > 3.2:
                self.active_camera_backend = "virtual_preview"
                sim_bgr = self._render_virtual_preview_frame()
                self.process_bgr_frame(sim_bgr, is_simulated=True)
                time.sleep(0.10)
            else:
                time.sleep(0.35)

        _release_local()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._control_thread = threading.Thread(target=self._control_loop, daemon=True)
        self._control_thread.start()
        self._capture_thread = threading.Thread(target=self._external_camera_loop, daemon=True)
        self._capture_thread.start()

    def stop(self) -> None:
        self._running = False
        self.motors.close()
        self.ultrasonic.close()

    def get_telemetry(self) -> Dict[str, object]:
        with self._lock:
            now_m = time.monotonic()
            frame_fresh = (now_m - self.last_frame_ts) <= 2.0 if self.last_frame_ts > 0 else False
            vis_cm = (
                float(self.latest_scene_info.get("visual_clearance_cm", 180.0))
                if frame_fresh and self.active_camera_backend != "virtual_preview"
                else None
            )
            safety = self.ultrasonic.evaluate_safety(
                visual_free_bias=float(self.latest_scene_info.get("visual_free_bias", 0.0)),
                visual_clearance_cm=vis_cm,
            )
            target_meta = (
                self.cfg.destinations.get(self.target_id) if self.target_id is not None else None
            )
            frame_age = (
                round(time.monotonic() - self.last_frame_ts, 1) if self.last_frame_ts > 0 else None
            )
            sensor_fresh = (
                (time.monotonic() - float(self.phone_sensors.get("last_update_ts") or 0.0)) <= 3.0
            )
            phone_view = dict(self.phone_sensors)
            phone_view["connected"] = sensor_fresh

            return {
                "state": self.state.value,
                "target_id": self.target_id,
                "current_station_id": self.current_station_id,
                "active_order_id": self.active_order_id,
                "autonomous_mode": self.autonomous_mode,
                "auto_kitchen_prep_sec": self.auto_kitchen_prep_sec,
                "guest_detected": self.guest_detected,
                "guest_count": self.guest_count if self.guest_detected else 0,
                "guest_box": self.guest_box if self.guest_detected else None,
                "guest_shirt_color_si": self.guest_shirt_color_si if self.guest_detected else "",
                "guest_x": self.guest_x_norm,
                "guest_y": self.guest_y_norm,
                "target": target_meta,
                "fps": self.fps,
                "frame_age_sec": frame_age,
                "active_camera_backend": self.active_camera_backend,
                "calibrated": self.detector.calibrated,
                "calibration_samples": len(self.calibrator.img_points),
                "camera_source": self.cfg.vision.camera_source,
                "scene": self.latest_scene_info,
                "phone_sensors": phone_view,
                "detections": self.latest_detections,
                "navigation": self.latest_nav_info,
                "motors": self.motors.status(),
                "esp32": self.motors.esp32.status(),
                "ultrasonic": safety,
                "orders_queue": self.orders.queue_summary(),
                "table_availability": self.orders.get_table_availability(),
                "auto_dispatch_ready_orders": self.cfg.auto_dispatch_ready_orders,
                "speech": self.last_speech,
                "destinations": self.cfg.destinations,
                "events": list(self.event_log)[:14],
            }
