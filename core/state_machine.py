"""Main Waiter Robot AI State Machine orchestrating Vision, Voice, Ultrasonic, and TB6612FNG Motors.

States:
  - IDLE
  - LISTENING
  - NAVIGATING_TO_TABLE
  - WAITING_AT_TABLE
  - RETURNING_HOME
  - OBSTACLE_PAUSED
  - MANUAL_OVERRIDE
  - EMERGENCY_STOP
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
from vision.calibration import ChessboardCalibrator
from vision.detector import ArucoPoseDetector
from voice.voice_assistant import LocalSpeakerTTS, parse_voice_command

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
    """Thread-safe robot brain integrating camera streams, ArUco pose, PID motors, and Sinhala TTS."""

    def __init__(self, cfg: Optional[RobotConfig] = None) -> None:
        self.cfg = cfg or RobotConfig.load()
        self._lock = threading.RLock()

        self.motors = TB6612MotorDriver(self.cfg.tb6612)
        self.ultrasonic = UltrasonicMonitor(self.cfg.ultrasonic)
        self.detector = ArucoPoseDetector(self.cfg.vision)
        self.navigator = MarkerNavigator(self.cfg.navigation, self.motors, self.ultrasonic)
        self.calibrator = ChessboardCalibrator()
        self.local_tts = LocalSpeakerTTS(enabled=False)

        self.state: RobotState = RobotState.IDLE
        self._resume_nav_state: Optional[RobotState] = None
        self.target_id: Optional[int] = None
        self._table_wait_started: Optional[float] = None
        self._last_obstacle_announce: float = 0.0

        self.latest_detections: List[Dict[str, object]] = []
        self.latest_nav_info: Dict[str, object] = {}
        self.latest_annotated_jpeg: Optional[bytes] = None
        self.latest_raw_bgr: Optional[np.ndarray] = None
        self.last_frame_ts: float = 0.0
        self.fps: float = 0.0

        self._speech_seq: int = 0
        self.last_speech: Dict[str, object] = {
            "seq": 0,
            "text_si": "වේටර් රොබෝ පද්ධතිය සූදානම්.",
            "text_en": "Waiter robot system is ready.",
        }
        self.event_log: Deque[Dict[str, object]] = deque(maxlen=40)

        self._running = False
        self._control_thread: Optional[threading.Thread] = None
        self._capture_thread: Optional[threading.Thread] = None
        self._capture_source_active: Optional[str] = None

        self._log_event("System initialized (TB6612FNG + ArUco + Sinhala Voice ready).")

    def _log_event(self, message: str) -> None:
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "state": self.state.value,
            "message": message,
        }
        self.event_log.appendleft(entry)
        logger.info("[%s] %s", self.state.value, message)

    def announce(self, text_si: str, text_en: str) -> None:
        """Queue a bilingual speech announcement for Phone/Tablet TTS and local speaker."""
        with self._lock:
            self._speech_seq += 1
            self.last_speech = {
                "seq": self._speech_seq,
                "text_si": text_si,
                "text_en": text_en,
            }
            self._log_event(f"🔊 {text_si} ({text_en})")
        self.local_tts.speak_async(text_en)

    # ------------------------------------------------------------------
    # Camera frame ingestion (Phone/Tablet WebSocket OR IP Webcam / USB)
    # ------------------------------------------------------------------
    def ingest_jpeg_frame(self, jpeg_bytes: bytes) -> bool:
        """Decode and process a JPEG frame sent from the Phone/Tablet browser camera."""
        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            return False
        self.process_bgr_frame(bgr)
        return True

    def process_bgr_frame(self, bgr: np.ndarray) -> None:
        """Run ArUco detection + 3D pose estimation and update annotated MJPEG frame."""
        now = time.monotonic()
        with self._lock:
            target = self.target_id
        detections, annotated = self.detector.detect(bgr, target_id=target, annotate=True)

        # Draw state banner at top of HUD
        h, w = annotated.shape[:2]
        cv2.rectangle(annotated, (0, 0), (w, 34), (20, 24, 34), -1)
        banner = f"STATE: {self.state.value}"
        if target is not None:
            dest_name = self.cfg.destinations.get(target, {}).get("name_en", f"ID {target}")
            banner += f"  |  TARGET: {dest_name} (ID {target})"
        cv2.putText(
            annotated,
            banner,
            (10, 23),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 255),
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
            self.latest_raw_bgr = bgr
            self.latest_detections = detections
            if ok:
                self.latest_annotated_jpeg = enc.tobytes()

    # ------------------------------------------------------------------
    # Commands & Voice Dispatch
    # ------------------------------------------------------------------
    def set_listening(self, active: bool = True) -> None:
        with self._lock:
            if active and self.state == RobotState.IDLE:
                self.state = RobotState.LISTENING
                self._log_event("Listening for voice command...")
            elif not active and self.state == RobotState.LISTENING:
                self.state = RobotState.IDLE

    def dispatch_to_destination(self, marker_id: int) -> Dict[str, object]:
        """Start autonomous navigation to a Table (ID 1..4) or Kitchen (ID 0)."""
        with self._lock:
            if marker_id not in self.cfg.destinations:
                return {"ok": False, "error": f"Unknown destination ID {marker_id}"}

            dest = self.cfg.destinations[marker_id]
            self.target_id = marker_id
            self._table_wait_started = None
            self.navigator.start_target()

            if marker_id == 0:
                self.state = RobotState.RETURNING_HOME
                self.announce(
                    "මම නැවත කුස්සිය වෙත යමින් සිටිමි.",
                    "Returning to the kitchen.",
                )
            else:
                self.state = RobotState.NAVIGATING_TO_TABLE
                self.announce(
                    f"මම {dest['name_si']} වෙත යමින් සිටිමි.",
                    f"Navigating to {dest['name_en']}.",
                )
            return {"ok": True, "state": self.state.value, "target_id": marker_id}

    def confirm_order_picked_up(self) -> Dict[str, object]:
        """Triggered at table when guest takes food (via tablet button or voice)."""
        with self._lock:
            self.announce(
                "ස්තූතියි! සුබ දවසක්. මම නැවත කුස්සියට යමි.",
                "Thank you! Enjoy your meal. Returning to the kitchen.",
            )
            self.target_id = 0
            self._table_wait_started = None
            self.navigator.start_target()
            self.state = RobotState.RETURNING_HOME
            return {"ok": True, "state": self.state.value, "target_id": 0}

    def emergency_stop(self) -> Dict[str, object]:
        """Immediately brake TB6612FNG motors and halt autonomous navigation."""
        with self._lock:
            self.motors.brake()
            self.target_id = None
            self._resume_nav_state = None
            self.state = RobotState.EMERGENCY_STOP
            self.announce("රොබෝවා හදිසි නැවතුමකට ලක් විය.", "Emergency stop activated.")
            return {"ok": True, "state": self.state.value}

    def reset_to_idle(self) -> Dict[str, object]:
        with self._lock:
            self.motors.stop()
            self.target_id = None
            self._resume_nav_state = None
            self._table_wait_started = None
            self.state = RobotState.IDLE
            self._log_event("State reset to IDLE.")
            return {"ok": True, "state": self.state.value}

    def manual_drive(self, direction: str, speed: float = 0.45) -> Dict[str, object]:
        """Manual D-pad control from Phone/Tablet."""
        with self._lock:
            if direction == "stop":
                self.motors.stop()
                if self.state == RobotState.MANUAL_OVERRIDE:
                    self.state = RobotState.IDLE
                return {"ok": True, "state": self.state.value}

            self.target_id = None
            self.state = RobotState.MANUAL_OVERRIDE
            if direction == "forward":
                self.motors.forward(speed)
            elif direction == "backward":
                self.motors.backward(speed)
            elif direction == "left":
                self.motors.turn_left(speed * 0.85)
            elif direction == "right":
                self.motors.turn_right(speed * 0.85)
            else:
                self.motors.stop()
            return {"ok": True, "state": self.state.value, "motors": self.motors.status()}

    def handle_voice_transcript(self, transcript: str) -> Dict[str, object]:
        """Parse Sinhala/English voice transcript and trigger matching state transition."""
        parsed = parse_voice_command(transcript)
        intent = parsed["intent"]
        self._log_event(f"🎤 Voice: '{transcript}' -> {intent}")

        if intent == "EMERGENCY_STOP":
            res = self.emergency_stop()
        elif intent == "RETURN_HOME":
            res = self.dispatch_to_destination(0)
        elif intent == "GOTO_TABLE" and parsed["target_id"] is not None:
            res = self.dispatch_to_destination(int(parsed["target_id"]))
        elif intent == "CONFIRM_PICKUP":
            if self.state == RobotState.WAITING_AT_TABLE:
                res = self.confirm_order_picked_up()
            else:
                res = self.dispatch_to_destination(0)
        else:
            if self.state == RobotState.LISTENING:
                self.state = RobotState.IDLE
            self.announce(
                "සමාවන්න, විධානය පැහැදිලි නැත. කරුණාකර මේස අංකය නැවත කියන්න.",
                "Sorry, command not recognized. Please state the table number.",
            )
            res = {"ok": False, "error": "Unrecognized voice command"}

        return {**parsed, **res}

    # ------------------------------------------------------------------
    # Background 20 Hz Control Loop & Optional IP Webcam Capture Loop
    # ------------------------------------------------------------------
    def step_control_once(self, now: Optional[float] = None) -> None:
        """Execute a single tick of the robot state machine."""
        t = time.monotonic() if now is None else now
        with self._lock:
            if self.state in (
                RobotState.NAVIGATING_TO_TABLE,
                RobotState.RETURNING_HOME,
                RobotState.OBSTACLE_PAUSED,
            ):
                if self.target_id is None:
                    self.motors.stop()
                    self.state = RobotState.IDLE
                    return

                # Require fresh camera frames (< 2.0s old) before moving motors
                frame_fresh = (t - self.last_frame_ts) <= 2.0 if self.last_frame_ts > 0 else False
                detections = self.latest_detections if frame_fresh else []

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
                            "කරුණාකර ඉඩ දෙන්න, ඉදිරියෙන් බාධකයක් ඇත.",
                            "Obstacle ahead. Please clear the way.",
                        )
                else:
                    if self.state == RobotState.OBSTACLE_PAUSED and self._resume_nav_state is not None:
                        self.state = self._resume_nav_state
                        self._resume_nav_state = None
                        self._log_event("Obstacle cleared — resuming navigation.")

                    if action == "ARRIVED":
                        arrived_id = self.target_id
                        dest = self.cfg.destinations.get(arrived_id, {})
                        if arrived_id == 0:
                            self.target_id = None
                            self.state = RobotState.IDLE
                            self.announce(
                                "මම කුස්සියට පැමිණියෙමි. ඊළඟ ඇණවුම සඳහා සූදානම්.",
                                "Arrived at the kitchen. Ready for the next order.",
                            )
                        else:
                            self.state = RobotState.WAITING_AT_TABLE
                            self._table_wait_started = t
                            self.announce(
                                f"{dest.get('name_si', 'මේසය')} වෙත පැමිණියෙමි. කරුණාකර ඔබගේ ආහාර ලබාගෙන තිරයේ බොත්තම ඔබන්න.",
                                f"Arrived at {dest.get('name_en', 'table')}. Please take your order and tap confirm.",
                            )
                    elif action == "SEARCH_TIMEOUT":
                        failed_id = self.target_id
                        self.target_id = None
                        self.state = RobotState.IDLE
                        self.announce(
                            f"සමාවන්න, මාකර් අංක {failed_id} සොයාගත නොහැක. කරුණාකර පරීක්ෂා කරන්න.",
                            f"Could not locate ArUco marker ID {failed_id}. Stopping safely.",
                        )

            elif self.state == RobotState.WAITING_AT_TABLE:
                self.motors.stop()
                if (
                    self._table_wait_started is not None
                    and (t - self._table_wait_started) >= self.cfg.navigation.table_wait_timeout_sec
                ):
                    self._log_event("Table wait timeout elapsed — auto-returning to kitchen.")
                    self.confirm_order_picked_up()

    def _control_loop(self) -> None:
        while self._running:
            try:
                self.step_control_once()
            except Exception as exc:
                logger.exception("Control loop error: %s", exc)
            time.sleep(0.05)

    def _external_camera_loop(self) -> None:
        """Pulls frames when camera_source is an IP Webcam URL (http://...) or USB index ('0')."""
        cap = None
        active_src = None
        while self._running:
            desired_src = self.cfg.vision.camera_source.strip()
            if not desired_src or desired_src == "phone_browser":
                if cap is not None:
                    cap.release()
                    cap = None
                    active_src = None
                time.sleep(0.5)
                continue

            if desired_src != active_src or cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                open_arg = int(desired_src) if desired_src.isdigit() else desired_src
                cap = cv2.VideoCapture(open_arg)
                active_src = desired_src
                if not cap.isOpened():
                    time.sleep(1.5)
                    continue
                self._log_event(f"Connected to camera stream: {desired_src}")

            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.2)
                cap.release()
                cap = None
                continue

            if frame.shape[1] > 640:
                scale = 640.0 / frame.shape[1]
                frame = cv2.resize(frame, (640, int(frame.shape[0] * scale)))
            self.process_bgr_frame(frame)
            time.sleep(0.03)

        if cap is not None:
            cap.release()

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
            safety = self.ultrasonic.evaluate_safety()
            target_meta = (
                self.cfg.destinations.get(self.target_id) if self.target_id is not None else None
            )
            frame_age = (
                round(time.monotonic() - self.last_frame_ts, 1) if self.last_frame_ts > 0 else None
            )
            return {
                "state": self.state.value,
                "target_id": self.target_id,
                "target": target_meta,
                "fps": self.fps,
                "frame_age_sec": frame_age,
                "calibrated": self.detector.calibrated,
                "calibration_samples": len(self.calibrator.img_points),
                "camera_source": self.cfg.vision.camera_source,
                "detections": self.latest_detections,
                "navigation": self.latest_nav_info,
                "motors": self.motors.status(),
                "ultrasonic": safety,
                "speech": self.last_speech,
                "destinations": self.cfg.destinations,
                "events": list(self.event_log)[:12],
            }
