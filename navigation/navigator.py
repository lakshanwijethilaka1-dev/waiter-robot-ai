"""Marker-guided navigation controller combining PID steering and ultrasonic safety."""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from config import NavigationConfig
from hardware.motors import TB6612MotorDriver
from hardware.ultrasonic import UltrasonicMonitor
from navigation.pid import PIDController


class MarkerNavigator:
    """Drives the robot smoothly toward a target ArUco marker while avoiding obstacles."""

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
        self._last_seen_dir: int = 1  # +1 = turn right, -1 = turn left

    def start_target(self) -> None:
        """Reset timers and PID state when beginning a new navigation leg."""
        now = time.monotonic()
        self._nav_start_time = now
        self._last_seen_time = None
        self.pid.kp = self.cfg.kp
        self.pid.ki = self.cfg.ki
        self.pid.kd = self.cfg.kd
        self.pid.reset()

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

        safety = self.ultrasonic.evaluate_safety()
        if safety["zone"] == "STOP":
            self.motors.brake()
            return {
                "action": "OBSTACLE_STOP",
                "target_id": target_id,
                "safety": safety,
                "left_speed": 0.0,
                "right_speed": 0.0,
            }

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

            # Proportional forward speed slowdown near destination
            slow_window = max(25.0, self.cfg.target_stop_distance_cm * 1.2)
            dist_margin = max(0.0, dist_cm - self.cfg.target_stop_distance_cm)
            approach_ratio = min(1.0, dist_margin / slow_window)
            fwd_speed = self.cfg.min_speed + approach_ratio * (
                self.cfg.base_speed - self.cfg.min_speed
            )
            # Reduce forward speed when steeply misaligned so robot turns cleanly
            fwd_speed *= max(0.35, 1.0 - 0.65 * abs(x_err))
            fwd_speed *= float(safety["speed_factor"])

            steer = self.pid.update(x_err, now=t)
            left_cmd = fwd_speed + steer
            right_cmd = fwd_speed - steer
            self.motors.drive(left_cmd, right_cmd)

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

        # Marker not visible in current frame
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

        # Rotate gently to scan for the target ArUco marker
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
