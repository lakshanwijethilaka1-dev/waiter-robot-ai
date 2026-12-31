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
    parse_voice_command,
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

        self.motors = TB6612MotorDriver(self.cfg.tb6612)
        self.ultrasonic = UltrasonicMonitor(self.cfg.ultrasonic)
        self.detector = ArucoPoseDetector(self.cfg.vision)
        self.navigator = MarkerNavigator(self.cfg.navigation, self.motors, self.ultrasonic)
        self.calibrator = ChessboardCalibrator()
        self.orders = OrderManager()
        self.local_tts = LocalSpeakerTTS(enabled=False)

        self.state: RobotState = RobotState.IDLE
        self._resume_nav_state: Optional[RobotState] = None
        self.target_id: Optional[int] = None
        self.active_order_id: Optional[int] = None
        self._table_wait_started: Optional[float] = None
        self._last_obstacle_announce: float = 0.0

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
        self.fps: float = 0.0

        self._speech_seq: int = 0
        self.last_speech: Dict[str, object] = {
            "seq": 0,
            "text_si": "වේටර් රොබෝ පද්ධතිය සූදානම්.",
            "text_en": "Waiter robot system is ready.",
            "tone": "ready",
        }
        self.event_log: Deque[Dict[str, object]] = deque(maxlen=45)

        self._running = False
        self._control_thread: Optional[threading.Thread] = None
        self._capture_thread: Optional[threading.Thread] = None

        self._log_event("System initialized (Phone/Tablet Full-Sensor Fusion + Order Webhook Queue).")

    def _log_event(self, message: str) -> None:
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "state": self.state.value,
            "message": message,
        }
        self.event_log.appendleft(entry)
        logger.info("[%s] %s", self.state.value, message)

    def announce(self, text_si: str, text_en: str, tone: str = "info") -> None:
        """Queue a bilingual speech + WebAudio chime event for the Phone/Tablet speaker."""
        with self._lock:
            self._speech_seq += 1
            self.last_speech = {
                "seq": self._speech_seq,
                "text_si": text_si,
                "text_en": text_en,
                "tone": tone,  # "info" | "arrival" | "warn" | "error"
            }
            self._log_event(f"🔊 {text_si} ({text_en})")
        self.local_tts.speak_async(text_en)

    # ------------------------------------------------------------------
    # Phone / Tablet IMU, Accelerometer, Battery, Mic, Torch Ingestion
    # ------------------------------------------------------------------
    def ingest_phone_sensors(self, payload: Dict[str, object]) -> Dict[str, object]:
        """Fuse real-time IMU orientation, accelerometer bump, battery, and mic telemetry from Phone/Tablet."""
        now = time.monotonic()
        with self._lock:
            heading = payload.get("heading_deg")
            pitch = float(payload.get("pitch_deg") or 0.0)
            roll = float(payload.get("roll_deg") or 0.0)
            accel_g = float(payload.get("accel_g") or 0.0)
            impact = bool(payload.get("impact") or accel_g >= 2.45)

            if heading is not None:
                self.navigator.imu_heading_deg = float(heading) % 360.0

            # Anti-spill tray tilt guard (Note: phone mounted upright on robot head may have ~75 deg pitch;
            # roll measures side-to-side chassis tilt directly!)
            tilt_abs = abs(roll)
            tilt_warning = tilt_abs >= 14.0
            self.navigator.tray_tilt_slowdown = 0.5 if tilt_warning else 1.0

            self.phone_sensors.update(
                {
                    "connected": True,
                    "heading_deg": round(float(heading), 1) if heading is not None else None,
                    "pitch_deg": round(pitch, 1),
                    "roll_deg": round(roll, 1),
                    "accel_g": round(accel_g, 2),
                    "battery_pct": payload.get("battery_pct", self.phone_sensors.get("battery_pct")),
                    "charging": payload.get("charging", self.phone_sensors.get("charging")),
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

            return {
                "ok": True,
                "recommend_torch": self.phone_sensors["recommend_torch"],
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
        self.process_bgr_frame(bgr)
        return True

    def process_bgr_frame(self, bgr: np.ndarray) -> None:
        """Run ArUco 3D pose + OpenCV floor/brightness analysis and build HUD JPEG."""
        now = time.monotonic()
        with self._lock:
            target = self.target_id

        detections, annotated = self.detector.detect(bgr, target_id=target, annotate=True)
        scene = analyze_scene_and_floor(bgr)

        h, w = annotated.shape[:2]
        cv2.rectangle(annotated, (0, 0), (w, 34), (20, 24, 34), -1)
        banner = f"STATE: {self.state.value}"
        if target is not None:
            dest_name = self.cfg.destinations.get(target, {}).get("name_en", f"ID {target}")
            banner += f" | TARGET: {dest_name}"
        if scene["low_light"]:
            banner += " | LOW-LIGHT (TORCH)"
        cv2.putText(
            annotated,
            banner,
            (10, 23),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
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
            self.latest_scene_info = scene
            self.navigator.visual_free_bias = float(scene["visual_free_bias"])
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
    ) -> Dict[str, object]:
        """Start autonomous navigation to a Table (ID 1..4) or Kitchen (ID 0)."""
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
                self.announce(
                    "මම නැවත කුස්සිය වෙත යමින් සිටිමි.",
                    "Returning to the kitchen.",
                    tone="info",
                )
            else:
                self.state = RobotState.NAVIGATING_TO_TABLE
                order_tag_si = f" (ඇණවුම් අංක {order_id})" if order_id else ""
                self.announce(
                    f"මම {dest['name_si']} වෙත යමින් සිටිමි{order_tag_si}.",
                    f"Navigating to {dest['name_en']}.",
                    tone="info",
                )
            return {
                "ok": True,
                "state": self.state.value,
                "target_id": marker_id,
                "order_id": order_id,
            }

    def try_dispatch_next_queued_order(self) -> Optional[Dict[str, object]]:
        """If robot is IDLE at the kitchen and auto-dispatch is enabled, launch next READY_FOR_ROBOT order."""
        with self._lock:
            if self.state != RobotState.IDLE or not self.cfg.auto_dispatch_ready_orders:
                return None
            next_order = self.orders.pop_next_ready_order()
            if next_order is None:
                return None
            table_id = int(next_order["table_id"])
            order_id = int(next_order["order_id"])
            self._log_event(f"📦 Auto-dispatching queued Order #{order_id} -> Table {table_id}")
            self.dispatch_to_destination(table_id, order_id=order_id)
            return next_order

    def confirm_order_picked_up(self) -> Dict[str, object]:
        """Triggered at table when guest takes food (via tablet button or voice)."""
        with self._lock:
            if self.target_id in range(1, 9):
                self.orders.complete_delivering_for_table(self.target_id)
            self.active_order_id = None
            self.announce(
                "ස්තූතියි! සුබ ආහාර වේලක්. මම නැවත මුළුතැන්ගෙයට යමි.",
                "Thank you! Enjoy your meal. Returning to the kitchen.",
                tone="info",
            )
            self.target_id = 0
            self._table_wait_started = None
            self.navigator.start_target()
            self.state = RobotState.RETURNING_HOME
            return {"ok": True, "state": self.state.value, "target_id": 0}

    def emergency_stop(self) -> Dict[str, object]:
        with self._lock:
            self.motors.brake()
            self.target_id = None
            self._resume_nav_state = None
            self.state = RobotState.EMERGENCY_STOP
            self.announce(
                "රොබෝවා හදිසි නැවතුමකට ලක් විය.",
                "Emergency stop activated.",
                tone="error",
            )
            return {"ok": True, "state": self.state.value}

    def reset_to_idle(self) -> Dict[str, object]:
        with self._lock:
            self.motors.stop()
            self.target_id = None
            self.active_order_id = None
            self._resume_nav_state = None
            self._table_wait_started = None
            self.state = RobotState.IDLE
            self._log_event("State reset to IDLE.")
            return {"ok": True, "state": self.state.value}

    def manual_drive(self, direction: str, speed: float = 0.45) -> Dict[str, object]:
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

    def handle_voice_interaction(
        self,
        audio_bytes: Optional[bytes] = None,
        audio_mime: str = "audio/webm",
        text_hint: str = "",
        surface: str = "robot_head",
        table_id: int = 1,
        cart: Optional[List[Dict[str, object]] ] = None,
        manual_tap: bool = False,
    ) -> Dict[str, object]:
        """Full Hands-Free Voice AI turn for Robot Head (/), Customer Menu (/menu), and Kitchen (/kitchen)."""
        import base64

        active_orders = self.orders.list_orders(active_only=True)
        ai = understand_voice_turn(
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
            text_hint=text_hint,
            menu=self.orders.menu,
            surface=surface,
            table_id=table_id,
            active_orders=active_orders,
            manual_tap=manual_tap,
        )
        if ai.get("ignore"):
            return {"ok": True, "ignore": True}

        intent = str(ai.get("intent") or "UNKNOWN").upper()
        transcript = str(ai.get("transcript") or text_hint or "").strip()
        lang = str(ai.get("lang") or "si")
        reply = str(ai.get("reply") or "").strip()
        target_tbl = ai.get("table_id") if ai.get("table_id") is not None else ai.get("target_id")
        eff_table = int(target_tbl) if target_tbl in range(1, 9) else max(1, min(8, int(table_id or 1)))

        menu_by_id = {m["id"]: m for m in self.orders.menu}
        resolved_items: List[Dict[str, object]] = []
        for raw_it in ai.get("items") or []:
            mid = str(raw_it.get("id") or "")
            meta = menu_by_id.get(mid)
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

        ui_action: Optional[str] = None
        created_order: Optional[Dict[str, object]] = None
        clear_cart = False

        self._log_event(f"🎙️ [{surface}] '{transcript}' -> {intent}")

        if intent == "EMERGENCY_STOP":
            self.emergency_stop()
            reply = reply or "හදිසි නැවතුම ක්‍රියාත්මක කළා."
        elif intent == "OPEN_MENU":
            ui_action = "OPEN_MENU"
            reply = reply or "සිරිදේවි හෝටලයේ ආහාර වර්ග පනස් හයම තිරයේ පෙන්වනවා. ඔබට අවශ්‍ය කෑම කටහඬින් කියන්න."
        elif intent == "CLOSE_MENU":
            ui_action = "CLOSE_MENU"
            reply = reply or "හරි, මෙනුව වැසුවා."
        elif intent == "ADD_TO_CART" and resolved_items:
            ui_action = "OPEN_MENU"
            names_si = ", ".join(f"{i['name_si']} {i['qty']}" for i in resolved_items)
            reply = reply or f"හරි, {names_si} ඇණවුමට එක් කළා. තහවුරු කිරීමට ඕඩර් එක දාන්න කියා කියන්න."
        elif intent in ("PLACE_ORDER", "PLACE_ORDER_DIRECT"):
            order_items = resolved_items if resolved_items else (cart or [])
            if order_items:
                created_order = self.orders.create_order(
                    table_id=eff_table,
                    items=order_items,
                    source="voice_ai",
                    mark_ready=False,
                )
                clear_cart = True
                reply = reply or f"හරි! මේස අංක {eff_table} සඳහා ඔබේ ඇණවුම කුස්සියට යැව්වා. ඇණවුම් අංකය {created_order['order_id']}."
            else:
                ui_action = "OPEN_MENU"
                reply = reply or "කරුණාකර පළමුව ඔබට අවශ්‍ය ආහාර වර්ග කටහඬින් කියන්න."
        elif intent == "KITCHEN_DISPATCH":
            marked = self.orders.mark_table_latest_ready(eff_table)
            if marked:
                self.try_dispatch_next_queued_order()
                reply = reply or f"හරි! මේස අංක {eff_table} ඇණවුම රැගෙන රොබෝ සිරි දැන් පිටත් වෙනවා."
            else:
                self.dispatch_to_destination(eff_table)
                reply = reply or f"මේස අංක {eff_table} වෙත රොබෝ සිරි පිටත් වෙනවා."
        elif intent == "RETURN_HOME":
            self.dispatch_to_destination(0)
            reply = reply or "මම නැවත මුළුතැන්ගෙය වෙත යමින් සිටිමි."
        elif intent == "GOTO_TABLE" and target_tbl is not None:
            dest_id = int(target_tbl)
            self.dispatch_to_destination(dest_id)
            dname = self.cfg.destinations.get(dest_id, {}).get("name_si", f"මේස අංක {dest_id}")
            reply = reply or f"මම {dname} වෙත යමින් සිටිමි."
        elif intent == "CONFIRM_PICKUP":
            if self.state == RobotState.WAITING_AT_TABLE:
                self.confirm_order_picked_up()
            else:
                self.dispatch_to_destination(0)
            reply = reply or "ස්තූතියි! සුබ ආහාර වේලක්. මම නැවත මුළුතැන්ගෙයට යමි."
        elif intent == "CHAT" and reply:
            pass
        else:
            reply = reply or "ආයුබෝවන්! මම සිරිදේවි හෝටලයේ රොබෝ සිරි. කෑම ඇණවුම් කිරීමට මෙනු එක කියන්න, නැතිනම් මේස අංකය කියන්න."

        audio_out, out_mime, tts_engine = synthesize_male_robot_voice(reply, lang=lang)
        audio_b64 = base64.b64encode(audio_out).decode("ascii") if audio_out else ""

        with self._lock:
            self._speech_seq += 1
            self.last_speech = {
                "seq": self._speech_seq,
                "text_si": reply,
                "text_en": reply,
                "tone": "info",
            }

        return {
            "ok": True,
            "ignore": False,
            "transcript": transcript,
            "reply": reply,
            "lang": lang,
            "intent": intent,
            "table_id": eff_table,
            "ui_action": ui_action,
            "cart_add": resolved_items if intent == "ADD_TO_CART" else [],
            "clear_cart": clear_cart,
            "order": created_order,
            "audio_b64": audio_b64,
            "audio_mime": out_mime,
            "voice_engine": tts_engine,
            "ai_engine": ai.get("engine", "local"),
            "state": self.state.value,
        }

    def handle_voice_transcript(self, transcript: str) -> Dict[str, object]:
        return self.handle_voice_interaction(text_hint=transcript, surface="robot_head")

    # ------------------------------------------------------------------
    # Background 20 Hz Control Loop & Optional IP Webcam Capture Loop
    # ------------------------------------------------------------------
    def step_control_once(self, now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else now
        with self._lock:
            if self.state == RobotState.IDLE:
                # Check if a ready order is waiting in the queue
                self.try_dispatch_next_queued_order()
                return

            if self.state in (
                RobotState.NAVIGATING_TO_TABLE,
                RobotState.RETURNING_HOME,
                RobotState.OBSTACLE_PAUSED,
            ):
                if self.target_id is None:
                    self.motors.stop()
                    self.state = RobotState.IDLE
                    return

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
                        dest = self.cfg.destinations.get(arrived_id, {})
                        if arrived_id == 0:
                            self.target_id = None
                            self.active_order_id = None
                            self.state = RobotState.IDLE
                            self.announce(
                                "මම කුස්සියට පැමිණියෙමි. ඊළඟ ඇණවුම සඳහා සූදානම්.",
                                "Arrived at the kitchen. Ready for the next order.",
                                tone="arrival",
                            )
                            self.try_dispatch_next_queued_order()
                        else:
                            self.state = RobotState.WAITING_AT_TABLE
                            self._table_wait_started = t
                            self.announce(
                                f"{dest.get('name_si', 'මේසය')} වෙත පැමිණියෙමි. කරුණාකර ඔබගේ ආහාර ලබාගෙන තිරයේ බොත්තම ඔබන්න.",
                                f"Arrived at {dest.get('name_en', 'table')}. Please take your order and tap confirm.",
                                tone="arrival",
                            )
                    elif action == "SEARCH_TIMEOUT":
                        failed_id = self.target_id
                        self.target_id = None
                        self.state = RobotState.IDLE
                        self.announce(
                            f"සමාවන්න, මාකර් අංක {failed_id} සොයාගත නොහැක. කරුණාකර පරීක්ෂා කරන්න.",
                            f"Could not locate ArUco marker ID {failed_id}. Stopping safely.",
                            tone="warn",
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
            safety = self.ultrasonic.evaluate_safety(
                visual_free_bias=float(self.latest_scene_info.get("visual_free_bias", 0.0))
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
                "active_order_id": self.active_order_id,
                "target": target_meta,
                "fps": self.fps,
                "frame_age_sec": frame_age,
                "calibrated": self.detector.calibrated,
                "calibration_samples": len(self.calibrator.img_points),
                "camera_source": self.cfg.vision.camera_source,
                "scene": self.latest_scene_info,
                "phone_sensors": phone_view,
                "detections": self.latest_detections,
                "navigation": self.latest_nav_info,
                "motors": self.motors.status(),
                "ultrasonic": safety,
                "orders_queue": self.orders.queue_summary(),
                "auto_dispatch_ready_orders": self.cfg.auto_dispatch_ready_orders,
                "speech": self.last_speech,
                "destinations": self.cfg.destinations,
                "events": list(self.event_log)[:14],
            }
