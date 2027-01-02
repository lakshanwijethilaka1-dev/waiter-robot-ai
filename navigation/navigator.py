"""Marker-guided navigation controller with PID steering and smart obstacle bypass maneuver."""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from config import NavigationConfig
from hardware.motors import TB6612MotorDriver
from hardware.ultrasonic import UltrasonicMonitor
from navigation.pid import PIDController


class MarkerNavigator:
    """Drives toward a target ArUco marker while pausing for or bypassing obstacles."""

    def __init__(
        self,
        cfg: NavigationConfig,
        motors: TB6612MotorDriver,
        ultrasonic: UltrasonicMonitor,
    ) -> None:
        self.cfg = cfg
        self.motors = motors
        self.ultrasonic = ultrasonic
        self.pid = PIDController(kp=cfg.kp, ki=cfg.ki, kd=cfg.kd)

        self._nav_start_time: Optional[float] = None
        self._last_seen_time: Optional[float] = None
        self._last_seen_dir: int = 1  # +1 = right, -1 = left

        # Smart obstacle bypass state (supports Phone/Tablet IMU Gyroscope heading!)
        self._obstacle_since: Optional[float] = None
        self._bypass_phase: Optional[str] = None  # "TURN_AWAY" | "PASS_FORWARD"
        self._bypass_phase_start: float = 0.0
        self._bypass_start_heading: Optional[float] = None
        self._bypass_dir: str = "right"
        self.visual_free_bias: float = 0.0
        self.visual_clearance_cm: Optional[float] = None
        self.imu_heading_deg: Optional[float] = None
        self.tray_tilt_slowdown: float = 1.0

    @staticmethod
    def _angle_diff_deg(a: float, b: float) -> float:
        """Shortest signed angle difference (a - b) in [-180, 180]."""
        d = (a - b + 180.0) % 360.0 - 180.0
        return d

    def start_target(self) -> None:
        """Reset timers, bypass state, and PID when starting a new navigation leg."""
        now = time.monotonic()
        self._nav_start_time = now
        self._last_seen_time = None
        self._obstacle_since = None
        self._bypass_phase = None
        self._bypass_start_heading = None
        self.pid.kp = self.cfg.kp
        self.pid.ki = self.cfg.ki
        self.pid.kd = self.cfg.kd
        self.pid.reset()

    def _run_bypass_maneuver(self, t: float, safety: Dict[str, object], target_id: int) -> Dict[str, object]:
        """Execute non-blocking TURN_AWAY -> PASS_FORWARD obstacle bypass phases."""
        if self._bypass_phase == "TURN_AWAY":
            elapsed = t - self._bypass_phase_start
            # Closed-loop IMU turn (40 deg) if Phone/Tablet gyroscope is active, else timed turn
            turned_enough = False
            if self.imu_heading_deg is not None and self._bypass_start_heading is not None:
                turned_deg = abs(self._angle_diff_deg(self.imu_heading_deg, self._bypass_start_heading))
                turned_enough = turned_deg >= 40.0 or elapsed >= (self.cfg.bypass_turn_sec * 2.0)
            else:
                turned_enough = elapsed >= self.cfg.bypass_turn_sec

            if not turned_enough:
                if self._bypass_dir == "right":
                    self.motors.turn_right(0.36)
                else:
                    self.motors.turn_left(0.36)
                return {
                    "action": "BYPASSING_OBSTACLE",
                    "bypass_phase": "TURN_AWAY",
                    "bypass_dir": self._bypass_dir,
                    "target_id": target_id,
                    "safety": safety,
                    "left_speed": self.motors.left_speed,
                    "right_speed": self.motors.right_speed,
                }
            # Transition to forward pass if front is now clear
            if safety["zone"] == "STOP":
                # Still blocked -> turn a bit longer or abort back to pause
                self._bypass_phase = None
                self._obstacle_since = t
                self.motors.brake()
                return {
                    "action": "OBSTACLE_STOP",
                    "target_id": target_id,
                    "safety": safety,
                    "left_speed": 0.0,
                    "right_speed": 0.0,
                }
            self._bypass_phase = "PASS_FORWARD"
            self._bypass_phase_start = t

        if self._bypass_phase == "PASS_FORWARD":
            if safety["zone"] == "STOP":
                self._bypass_phase = None
                self._obstacle_since = t
                self.motors.brake()
                return {
                    "action": "OBSTACLE_STOP",
                    "target_id": target_id,
                    "safety": safety,
                    "left_speed": 0.0,
                    "right_speed": 0.0,
                }
            elapsed = t - self._bypass_phase_start
            if elapsed < self.cfg.bypass_forward_sec:
                self.motors.forward(self.cfg.min_speed + 0.08)
                return {
                    "action": "BYPASSING_OBSTACLE",
                    "bypass_phase": "PASS_FORWARD",
                    "bypass_dir": self._bypass_dir,
                    "target_id": target_id,
                    "safety": safety,
                    "left_speed": self.motors.left_speed,
                    "right_speed": self.motors.right_speed,
                }
            # Finished passing obstacle -> turn back toward original target side to re-acquire ArUco
            self._last_seen_dir = -1 if self._bypass_dir == "right" else 1
            self._bypass_phase = None
            self._obstacle_since = None
            self._nav_start_time = t
            self.pid.reset()

        return {}

    def step(
        self,
        target_id: int,
        detections: List[Dict[str, object]],
        now: Optional[float] = None,
    ) -> Dict[str, object]:
        """Execute one navigation control cycle and return telemetry."""
        t = time.monotonic() if now is None else now
        if self._nav_start_time is None:
            self._nav_start_time = t

        safety = self.ultrasonic.evaluate_safety(
            visual_free_bias=self.visual_free_bias,
            visual_clearance_cm=self.visual_clearance_cm,
        )

        # Continue an active obstacle bypass maneuver if in progress
        if self._bypass_phase is not None:
            res = self._run_bypass_maneuver(t, safety, target_id)
            if res:
                return res

        if safety["zone"] == "STOP":
            if self._obstacle_since is None:
                self._obstacle_since = t

            blocked_dur = t - self._obstacle_since
            if (
                self.cfg.obstacle_mode == "smart_bypass"
                and blocked_dur >= self.cfg.bypass_wait_sec
            ):
                self._bypass_dir = str(safety.get("preferred_bypass", "right"))
                self._bypass_phase = "TURN_AWAY"
                self._bypass_phase_start = t
                self._bypass_start_heading = self.imu_heading_deg
                return self._run_bypass_maneuver(t, safety, target_id)

            self.motors.brake()
            return {
                "action": "OBSTACLE_STOP",
                "blocked_sec": round(blocked_dur, 1),
                "target_id": target_id,
                "safety": safety,
                "left_speed": 0.0,
                "right_speed": 0.0,
            }

        self._obstacle_since = None
        target_det = next((d for d in detections if d["id"] == target_id), None)

        if target_det is not None:
            self._last_seen_time = t
            x_err = float(target_det["x_error"])
            dist_cm = float(target_det["distance_cm"])
            self._last_seen_dir = 1 if x_err >= 0 else -1

            if dist_cm <= self.cfg.target_stop_distance_cm:
                self.motors.brake()
                self.pid.reset()
                return {
                    "action": "ARRIVED",
                    "target_id": target_id,
                    "distance_cm": dist_cm,
                    "x_error": x_err,
                    "safety": safety,
                    "left_speed": 0.0,
                    "right_speed": 0.0,
                }

            slow_window = max(25.0, self.cfg.target_stop_distance_cm * 1.2)
            dist_margin = max(0.0, dist_cm - self.cfg.target_stop_distance_cm)
            approach_ratio = min(1.0, dist_margin / slow_window)
            fwd_speed = self.cfg.min_speed + approach_ratio * (
                self.cfg.base_speed - self.cfg.min_speed
            )
            fwd_speed *= max(0.35, 1.0 - 0.65 * abs(x_err))
            fwd_speed *= float(safety["speed_factor"]) * float(self.tray_tilt_slowdown)

            steer = self.pid.update(x_err, now=t)
            self.motors.drive(fwd_speed + steer, fwd_speed - steer)

            return {
                "action": "TRACKING",
                "target_id": target_id,
                "distance_cm": dist_cm,
                "x_error": x_err,
                "steer": round(steer, 3),
                "safety": safety,
                "left_speed": self.motors.left_speed,
                "right_speed": self.motors.right_speed,
            }

        if (
            self._last_seen_time is not None
            and (t - self._last_seen_time) <= self.cfg.marker_lost_grace_sec
        ):
            self.motors.stop()
            return {
                "action": "MARKER_GRACE_WAIT",
                "target_id": target_id,
                "safety": safety,
                "left_speed": 0.0,
                "right_speed": 0.0,
            }

        ref_time = self._last_seen_time or self._nav_start_time
        if (t - ref_time) > self.cfg.search_timeout_sec:
            self.motors.stop()
            return {
                "action": "SEARCH_TIMEOUT",
                "target_id": target_id,
                "safety": safety,
                "left_speed": 0.0,
                "right_speed": 0.0,
            }

        turn_spd = self.cfg.search_turn_speed * float(safety["speed_factor"])
        if self._last_seen_dir >= 0:
            self.motors.turn_right(turn_spd)
        else:
            self.motors.turn_left(turn_spd)

        return {
            "action": "SEARCHING",
            "target_id": target_id,
            "safety": safety,
            "left_speed": self.motors.left_speed,
            "right_speed": self.motors.right_speed,
        }
